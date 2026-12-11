"""Intent-vs-Outcome capture and ADK ObservabilityPlugin for tool & agent telemetry."""

from __future__ import annotations

import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from travel_rebooking_agent.observability.logging_config import get_logger
from travel_rebooking_agent.observability.pii_redactor import PiiRedactor, get_pii_redactor
from travel_rebooking_agent.observability.tracing import get_current_trace_context, get_tracer


@dataclass
class IntentOutcomeRecord:
    """Structured audit record pairing an agent's pre-execution intent with post-execution outcome."""

    intent_id: str
    agent_name: str
    tool_name: str
    intended_action: str
    redacted_args: dict[str, Any]
    trace_id: str
    span_id: str
    started_monotonic: float = field(default_factory=time.monotonic)
    outcome_status: str | None = None
    outcome_summary: dict[str, Any] | None = None
    latency_ms: float | None = None
    intent_matched_outcome: bool | None = None


class IntentOutcomeTracker:
    """Tracks paired pre-execution Intent and post-execution Outcome structured JSON logs."""

    def __init__(self, *, redactor: PiiRedactor | None = None, max_records: int = 500) -> None:
        self._redactor = redactor or get_pii_redactor()
        self._logger = get_logger("observability.intent_outcome")
        self._pending: dict[str, IntentOutcomeRecord] = {}
        self._history: deque[IntentOutcomeRecord] = deque(maxlen=max_records)

    def record_intent(
        self,
        *,
        agent_name: str,
        tool_name: str,
        intended_action: str,
        tool_args: dict[str, Any],
    ) -> str:
        """Log the agent's intended tool action BEFORE execution and return an `intent_id`."""
        intent_id = f"int-{uuid.uuid4().hex[:12]}"
        trace_ctx = get_current_trace_context()
        redacted_args = self._redactor.redact_value(tool_args)

        record = IntentOutcomeRecord(
            intent_id=intent_id,
            agent_name=agent_name,
            tool_name=tool_name,
            intended_action=intended_action,
            redacted_args=redacted_args,
            trace_id=trace_ctx["trace_id"],
            span_id=trace_ctx["span_id"],
        )
        self._pending[intent_id] = record

        self._logger.info(
            "tool.intent",
            intent_id=intent_id,
            agent_name=agent_name,
            tool_name=tool_name,
            intended_action=intended_action,
            tool_args=redacted_args,
        )
        return intent_id

    def record_outcome(
        self,
        *,
        intent_id: str,
        result: Any,
        override_status: str | None = None,
    ) -> IntentOutcomeRecord | None:
        """Log the actual outcome AFTER execution and pair it with the recorded intent."""
        record = self._pending.pop(intent_id, None)
        if record is None:
            return None

        latency_ms = round((time.monotonic() - record.started_monotonic) * 1000.0, 2)
        redacted_result = self._redactor.redact_value(result)

        if override_status is not None:
            outcome_status = override_status
        elif isinstance(redacted_result, dict):
            raw_status = str(redacted_result.get("status", "ok")).lower()
            outcome_status = raw_status
        else:
            outcome_status = "ok"

        matched = outcome_status in {"ok", "committed", "canceled", "success"}
        summary = (
            {
                "status": outcome_status,
                "error_code": redacted_result.get("error_code"),
                "message": redacted_result.get("message"),
            }
            if isinstance(redacted_result, dict)
            else {"result_type": type(redacted_result).__name__}
        )

        record.outcome_status = outcome_status
        record.outcome_summary = summary
        record.latency_ms = latency_ms
        record.intent_matched_outcome = matched
        self._history.append(record)

        self._logger.info(
            "tool.outcome",
            intent_id=record.intent_id,
            agent_name=record.agent_name,
            tool_name=record.tool_name,
            outcome_status=outcome_status,
            intent_matched_outcome=matched,
            latency_ms=latency_ms,
            outcome_summary=summary,
        )
        return record

    def get_recent_records(self) -> list[IntentOutcomeRecord]:
        """Return completed PII-scrubbed intent-vs-outcome records for verification/auditing."""
        return list(self._history)

    def clear(self) -> None:
        """Clear in-memory audit buffers (used for test isolation)."""
        self._pending.clear()
        self._history.clear()


_GLOBAL_TRACKER = IntentOutcomeTracker()


def get_intent_outcome_tracker() -> IntentOutcomeTracker:
    """Return the process-wide IntentOutcomeTracker singleton."""
    return _GLOBAL_TRACKER


class ObservabilityPlugin(BasePlugin):
    """ADK BasePlugin capturing OpenTelemetry spans and Intent-vs-Outcome structured logs."""

    def __init__(
        self,
        *,
        tracker: IntentOutcomeTracker | None = None,
        redactor: PiiRedactor | None = None,
    ) -> None:
        super().__init__(name="travel_rebooking_observability")
        self._tracker = tracker or get_intent_outcome_tracker()
        self._redactor = redactor or get_pii_redactor()
        self._logger = get_logger("observability.plugin")
        self._active_tool_intents: dict[str, str] = {}
        self._active_tool_spans: dict[str, Any] = {}
        self._active_agent_spans: dict[str, Any] = {}

    async def before_agent_callback(self, *, agent: Any, callback_context: CallbackContext) -> None:
        """Start an OpenTelemetry span when an ADK sub-agent begins execution."""
        agent_name = getattr(agent, "name", getattr(callback_context, "agent_name", "unknown"))
        tracer = get_tracer("travel_rebooking_agent.agents")
        span = tracer.start_span(f"agent.{agent_name}")
        span.set_attribute("agent.name", agent_name)
        key = f"{getattr(callback_context, 'invocation_id', 'inv')}:{agent_name}"
        self._active_agent_spans[key] = span
        self._logger.info("agent.start", agent_name=agent_name)
        return None

    async def after_agent_callback(self, *, agent: Any, callback_context: CallbackContext) -> None:
        """Finish the active sub-agent OpenTelemetry span."""
        agent_name = getattr(agent, "name", getattr(callback_context, "agent_name", "unknown"))
        key = f"{getattr(callback_context, 'invocation_id', 'inv')}:{agent_name}"
        span = self._active_agent_spans.pop(key, None)
        if span is not None:
            span.end()
        self._logger.info("agent.end", agent_name=agent_name)
        return None

    @staticmethod
    def _is_self_instrumented_tool(tool: BaseTool) -> bool:
        """Return True if a tool uses `ToolExecutionHelper` so we avoid duplicate spans/logs."""
        func = getattr(tool, "func", None)
        module = getattr(func, "__module__", "")
        return isinstance(module, str) and module.startswith("travel_rebooking_agent.tools.")

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        """Log pre-execution tool intent and open an OTel span for external/non-helper tools."""
        if self._is_self_instrumented_tool(tool):
            return None

        agent_name = getattr(tool_context, "agent_name", "unknown_agent")
        call_key = f"{id(tool_context)}:{tool.name}"
        tracer = get_tracer("travel_rebooking_agent.tools")
        span = tracer.start_span(f"tool.{tool.name}")
        span.set_attribute("tool.name", tool.name)
        span.set_attribute("agent.name", agent_name)
        self._active_tool_spans[call_key] = span

        intent_id = self._tracker.record_intent(
            agent_name=agent_name,
            tool_name=tool.name,
            intended_action=f"Execute tool '{tool.name}' on behalf of '{agent_name}'",
            tool_args=tool_args,
        )
        self._active_tool_intents[call_key] = intent_id
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: Any,
    ) -> Any | None:
        """Record post-execution outcome paired with intent and close external tool spans."""
        if self._is_self_instrumented_tool(tool):
            return None

        call_key = f"{id(tool_context)}:{tool.name}"
        intent_id = self._active_tool_intents.pop(call_key, None)
        if intent_id is not None:
            record = self._tracker.record_outcome(intent_id=intent_id, result=result)
            span = self._active_tool_spans.pop(call_key, None)
            if span is not None:
                if record and record.outcome_status:
                    span.set_attribute("tool.outcome_status", record.outcome_status)
                span.end()
        else:
            span = self._active_tool_spans.pop(call_key, None)
            if span is not None:
                span.end()
        return None
