"""Reusable helper classes for AgentOps tool execution and rebooking fare-policy math."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from travel_rebooking_agent.observability.intent_outcome import get_intent_outcome_tracker
from travel_rebooking_agent.observability.tracing import start_span
from travel_rebooking_agent.tools.errors import build_guided_error, build_validation_error

ModelT = TypeVar("ModelT", bound=BaseModel)


class ToolExecutionHelper:
    """Context manager standardizing tracing, Intent-vs-Outcome logging, and schema validation.

    Centralizes the repetitive AgentOps lifecycle shared by every tool function:
    1. Opens a linked OpenTelemetry child span (`tool.<tool_name>`).
    2. Logs a PII-scrubbed pre-execution `tool.intent` event.
    3. Validates raw LLM arguments against strict Pydantic schemas (returning guided errors
       instead of crashing).
    4. Logs the matching post-execution `tool.outcome` event on success, guided error, or pause.
    """

    def __init__(
        self,
        *,
        tool_name: str,
        intended_action: str,
        tool_args: dict[str, Any],
        tool_context: Any | None = None,
        span_attributes: dict[str, Any] | None = None,
    ) -> None:
        self.tool_name = tool_name
        self.intended_action = intended_action
        self.tool_args = tool_args
        self.agent_name = getattr(tool_context, "agent_name", "direct_caller")
        self._span_attributes = {"tool.name": tool_name, **(span_attributes or {})}
        self._tracker = get_intent_outcome_tracker()
        self._span_cm: AbstractContextManager[Any] | None = None
        self._intent_id: str | None = None
        self._outcome_recorded: bool = False

    def __enter__(self) -> ToolExecutionHelper:
        self._span_cm = start_span(f"tool.{self.tool_name}", attributes=self._span_attributes)
        self._span_cm.__enter__()
        self._intent_id = self._tracker.record_intent(
            agent_name=self.agent_name,
            tool_name=self.tool_name,
            intended_action=self.intended_action,
            tool_args=self.tool_args,
        )
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        # Ensure every recorded intent gets a paired outcome even if an unexpected error occurs.
        if not self._outcome_recorded and self._intent_id is not None:
            self._tracker.record_outcome(
                intent_id=self._intent_id,
                result={"status": "error", "message": str(exc) if exc else "aborted"},
                override_status="error",
            )
            self._outcome_recorded = True
        if self._span_cm is not None:
            self._span_cm.__exit__(exc_type, exc, tb)

    def _record_once(self, result: dict[str, Any], *, override_status: str | None = None) -> dict[str, Any]:
        if not self._outcome_recorded and self._intent_id is not None:
            self._tracker.record_outcome(
                intent_id=self._intent_id,
                result=result,
                override_status=override_status,
            )
            self._outcome_recorded = True
        return result

    def validate(
        self,
        schema_cls: type[ModelT],
        *,
        recovery_instructions: str,
        suggested_next_tool: str | None = None,
        raw_args: dict[str, Any] | None = None,
    ) -> tuple[ModelT | None, dict[str, Any] | None]:
        """Validate tool inputs via Pydantic, returning `(model, None)` or `(None, guided_error)`."""
        try:
            validated = schema_cls(**(raw_args if raw_args is not None else self.tool_args))
            return validated, None
        except ValidationError as exc:
            err = build_validation_error(
                tool_name=self.tool_name,
                exc=exc,
                recovery_instructions=recovery_instructions,
                suggested_next_tool=suggested_next_tool,
            )
            return None, self._record_once(err)

    def fail(
        self,
        *,
        error_code: str,
        message: str,
        recovery_instructions: str,
        suggested_next_tool: str | None = None,
        details: dict[str, Any] | None = None,
        override_status: str | None = None,
    ) -> dict[str, Any]:
        """Build a guided `ToolErrorResponse`, log its paired outcome, and return it."""
        err = build_guided_error(
            error_code=error_code,
            message=message,
            recovery_instructions=recovery_instructions,
            suggested_next_tool=suggested_next_tool,
            details=details,
        )
        return self._record_once(err, override_status=override_status)

    def succeed(
        self,
        response_model: BaseModel,
        *,
        override_status: str | None = None,
    ) -> dict[str, Any]:
        """Serialize a validated Pydantic response, log its paired outcome, and return it."""
        payload = response_model.model_dump(mode="json")
        return self._record_once(payload, override_status=override_status)

    def passthrough(
        self,
        result: dict[str, Any],
        *,
        override_status: str | None = None,
    ) -> dict[str, Any]:
        """Record and return an already-formatted dict returned by a downstream helper/tool."""
        return self._record_once(result, override_status=override_status)


@dataclass(frozen=True)
class FareDeltaEvaluation:
    """Computed fare difference, waiver status, and HITL requirement for a candidate rebooking."""

    weather_waiver_applied: bool
    net_cost_delta_usd: float
    requires_human_confirmation: bool
    policy_explanation: str


class FarePolicyCalculator:
    """Stateless domain helper centralizing weather-waiver, fare-delta, and budget-cap rules."""

    @staticmethod
    def evaluate_rebooking_delta(
        *,
        original_fare_usd: float,
        orig_flight: dict[str, Any] | None,
        cand_flight: dict[str, Any],
        require_hitl_above_usd: float = 0.0,
    ) -> FareDeltaEvaluation:
        """Compute exact net cost delta and whether airline weather-waiver protection applies.

        Weather waivers waive fare differences ONLY when three policy conditions hold:
        1. Original flight has an active weather waiver.
        2. Replacement flight is operated by the same airline.
        3. Replacement cabin is explicitly included in `waiver_eligible_cabins`.
        """
        cand_fare = float(cand_flight["price_usd"])
        waiver_active = bool(orig_flight and orig_flight["weather_waiver_active"])
        same_airline = bool(orig_flight and orig_flight["airline"] == cand_flight["airline"])
        cabin_covered = cand_flight["cabin_class"] in cand_flight.get("waiver_eligible_cabins", [])

        weather_waiver_applied = waiver_active and same_airline and cabin_covered
        if weather_waiver_applied:
            net_delta = 0.0
            explanation = (
                f"Weather waiver applied on {cand_flight['airline']} ({cand_flight['cabin_class']}): "
                f"$0.00 net fare difference (waives ${max(0.0, cand_fare - original_fare_usd):.2f} gap)."
            )
        else:
            net_delta = round(max(0.0, cand_fare - original_fare_usd), 2)
            explanation = (
                f"Weather waiver does not cover {cand_flight['cabin_class']} on "
                f"{cand_flight['airline']}. Net fare difference is ${net_delta:.2f} "
                f"(candidate ${cand_fare:.2f} minus original ${original_fare_usd:.2f})."
            )

        requires_hitl = net_delta > require_hitl_above_usd or not bool(cand_flight["refundable"])
        return FareDeltaEvaluation(
            weather_waiver_applied=weather_waiver_applied,
            net_cost_delta_usd=net_delta,
            requires_human_confirmation=requires_hitl,
            policy_explanation=explanation,
        )

    @staticmethod
    def exceeds_autonomous_budget(
        *,
        candidate_fare_usd: float,
        max_autonomous_budget_usd: float,
        weather_waiver_applied: bool,
    ) -> bool:
        """Return True if a non-waiver fare breaches the configured spend-policy ceiling."""
        return candidate_fare_usd > max_autonomous_budget_usd and not weather_waiver_applied
