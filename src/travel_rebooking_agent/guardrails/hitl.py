"""Explicit Human-in-the-Loop (HITL) confirmation gate for high-stakes travel actions."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from travel_rebooking_agent.models.schemas import ApprovalPromptPayload
from travel_rebooking_agent.observability.logging_config import get_logger

_LOGGER = get_logger("guardrails.hitl")


class HitlDecision:
    """Normalized confirmation state resolved from ADK ToolContext or explicit parameter."""

    def __init__(
        self,
        *,
        state: Literal["approved", "declined", "pending"],
        approval_prompt: ApprovalPromptPayload | None = None,
    ) -> None:
        self.state = state
        self.approval_prompt = approval_prompt


class HitlApprovalGate:
    """Enforces explicit human confirmation before financial or cancellation mutations.

    Integrates natively with Google ADK's `tool_context.request_confirmation()` pause/resume
    mechanism when invoked inside a resumable ADK `App`, and supports explicit `human_confirmed`
    decisions for deterministic CLI workflows and automated evaluation suites.
    """

    def __init__(self, *, require_confirmation_above_usd: float = 0.0) -> None:
        self._threshold_usd = require_confirmation_above_usd

    def evaluate(
        self,
        *,
        action_type: Literal["commit_flight_rebooking", "cancel_hotel_reservation_with_penalty"],
        target_id: str,
        financial_impact_usd: float,
        refundable: bool,
        summary: str,
        policy_notes: list[str],
        human_confirmed: bool | None = None,
        tool_context: Any | None = None,
        always_require_for_non_refundable: bool = True,
    ) -> HitlDecision:
        """Determine whether a high-stakes action can proceed, was declined, or must pause.

        When confirmation is required and not yet granted:
        - Calls `tool_context.request_confirmation(hint=..., payload=...)` if an ADK ToolContext
          is active, pausing agent execution safely until the human responds.
        - Returns `HitlDecision(state="pending", approval_prompt=...)`.
        """
        needs_gate = (
            financial_impact_usd > self._threshold_usd
            or (always_require_for_non_refundable and not refundable)
            or action_type == "cancel_hotel_reservation_with_penalty"
        )

        # ADK tool_confirmation takes precedence over human_confirmed when resuming a paused run.
        tc_confirmation = getattr(tool_context, "tool_confirmation", None)
        if tc_confirmation is not None:
            confirmed = bool(getattr(tc_confirmation, "confirmed", False))
            payload = getattr(tc_confirmation, "payload", None) or {}
            note = str(payload.get("note", "")) if isinstance(payload, dict) else ""
            if confirmed:
                _LOGGER.info(
                    "hitl.approved_via_tool_context",
                    action_type=action_type,
                    target_id=target_id,
                    financial_impact_usd=financial_impact_usd,
                    approver_note=note,
                )
                return HitlDecision(state="approved")
            _LOGGER.info(
                "hitl.declined_via_tool_context",
                action_type=action_type,
                target_id=target_id,
                financial_impact_usd=financial_impact_usd,
                approver_note=note,
            )
            return HitlDecision(state="declined")

        if human_confirmed is True:
            _LOGGER.info(
                "hitl.approved_explicit",
                action_type=action_type,
                target_id=target_id,
                financial_impact_usd=financial_impact_usd,
            )
            return HitlDecision(state="approved")

        if human_confirmed is False:
            _LOGGER.info(
                "hitl.declined_explicit",
                action_type=action_type,
                target_id=target_id,
                financial_impact_usd=financial_impact_usd,
            )
            return HitlDecision(state="declined")

        if not needs_gate:
            return HitlDecision(state="approved")

        approval_prompt = ApprovalPromptPayload(
            approval_request_id=f"hitl-{uuid.uuid4().hex[:10]}",
            action_type=action_type,
            target_id=target_id,
            financial_impact_usd=round(financial_impact_usd, 2),
            refundable=refundable,
            summary=summary,
            policy_notes=policy_notes,
        )

        # Pause natively inside Google ADK resumable runner when ToolContext is provided
        request_confirmation_fn = getattr(tool_context, "request_confirmation", None)
        if callable(request_confirmation_fn):
            request_confirmation_fn(
                hint=(
                    f"Human confirmation required for {action_type} on {target_id}: "
                    f"{summary} (Financial impact: ${financial_impact_usd:.2f}, "
                    f"refundable={refundable})."
                ),
                payload=approval_prompt.model_dump(mode="json"),
            )

        _LOGGER.info(
            "hitl.confirmation_requested",
            approval_request_id=approval_prompt.approval_request_id,
            action_type=action_type,
            target_id=target_id,
            financial_impact_usd=financial_impact_usd,
            refundable=refundable,
        )
        return HitlDecision(state="pending", approval_prompt=approval_prompt)
