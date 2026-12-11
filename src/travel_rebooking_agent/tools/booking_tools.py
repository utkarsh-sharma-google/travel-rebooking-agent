"""High-stakes HITL-gated flight rebooking and hotel penalty-cancellation tools."""

from typing import Any

from google.adk.tools.tool_context import ToolContext

from travel_rebooking_agent.config.settings import get_settings
from travel_rebooking_agent.guardrails.hitl import HitlApprovalGate
from travel_rebooking_agent.memory.persistent_store import get_memory_store
from travel_rebooking_agent.models.schemas import (
    CancelHotelReservationRequest,
    CancelHotelReservationResponse,
    CommitFlightRebookingRequest,
    CommitFlightRebookingResponse,
)
from travel_rebooking_agent.tools.flight_tools import calculate_rebooking_cost_delta
from travel_rebooking_agent.tools.helpers import FarePolicyCalculator, ToolExecutionHelper


def commit_flight_rebooking(
    original_booking_id: str,
    new_flight_id: str,
    human_confirmed: bool | None = None,
    approval_note: str = "",
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Commit a flight rebooking onto a replacement flight behind an explicit HITL confirmation gate.

    HIGH-STAKES ACTION: Always call `calculate_rebooking_cost_delta` first. Whenever the net
    fare delta exceeds the HITL threshold or the candidate fare is non-refundable, this tool
    explicitly pauses and requests human confirmation via ADK `ToolContext.request_confirmation`
    before modifying the booking.

    Args:
        original_booking_id: Existing synthetic flight booking ID matching `FLT-XXXX` (e.g., "FLT-1001").
        new_flight_id: Verified available replacement flight ID (e.g., "TP-410" or "TP-412").
        human_confirmed: Explicit confirmation flag (True=approved, False=declined, None=pause/ask).
        approval_note: Optional short rationale from the traveler.
        tool_context: Optional ADK ToolContext injected automatically at runtime.

    Returns:
        Schema-validated `CommitFlightRebookingResponse` with status `confirmation_required`,
        `declined`, or `committed` (including synthetic `confirmation_pnr`), or a guided
        `ToolErrorResponse`.
    """
    settings = get_settings()
    with ToolExecutionHelper(
        tool_name="commit_flight_rebooking",
        intended_action=f"Commit rebooking {original_booking_id} -> {new_flight_id}",
        tool_args={
            "original_booking_id": original_booking_id,
            "new_flight_id": new_flight_id,
            "human_confirmed": human_confirmed,
            "approval_note": approval_note,
        },
        tool_context=tool_context,
        span_attributes={"booking.id": original_booking_id, "new_flight.id": new_flight_id},
    ) as helper:
        req, err = helper.validate(
            CommitFlightRebookingRequest,
            recovery_instructions=(
                "Provide a valid `FLT-XXXX` booking ID and candidate flight ID from "
                "`calculate_rebooking_cost_delta`."
            ),
            suggested_next_tool="calculate_rebooking_cost_delta",
        )
        if err is not None:
            return err
        assert req is not None

        # Recompute cost & waiver from authoritative store state rather than trusting chat text.
        delta_result = calculate_rebooking_cost_delta(
            original_booking_id=req.original_booking_id,
            candidate_flight_id=req.new_flight_id,
            tool_context=tool_context,
        )
        if delta_result.get("status") == "error":
            return helper.passthrough(delta_result)

        net_delta = float(delta_result["net_cost_delta_usd"])
        candidate_fare = float(delta_result["candidate_fare_usd"])
        refundable = bool(delta_result["candidate_refundable"])

        if FarePolicyCalculator.exceeds_autonomous_budget(
            candidate_fare_usd=candidate_fare,
            max_autonomous_budget_usd=settings.max_autonomous_budget_usd,
            weather_waiver_applied=bool(delta_result["weather_waiver_applied"]),
        ):
            return helper.fail(
                error_code="POLICY_BUDGET_CAP_EXCEEDED",
                message=(
                    f"Candidate flight {req.new_flight_id} (${candidate_fare:.2f}) exceeds the "
                    f"maximum allowed spend policy ceiling (${settings.max_autonomous_budget_usd:.2f})."
                ),
                recovery_instructions=(
                    "Select a lower-cost flight via `search_available_flights` within the policy "
                    "budget ceiling or escalate to a travel administrator."
                ),
                suggested_next_tool="search_available_flights",
                details={
                    "candidate_fare_usd": candidate_fare,
                    "max_budget_usd": settings.max_autonomous_budget_usd,
                },
                override_status="blocked_by_policy",
            )

        gate = HitlApprovalGate(require_confirmation_above_usd=settings.require_hitl_above_usd)
        decision = gate.evaluate(
            action_type="commit_flight_rebooking",
            target_id=req.original_booking_id,
            financial_impact_usd=net_delta,
            refundable=refundable,
            summary=(
                f"Rebook {req.original_booking_id} onto {req.new_flight_id} "
                f"(arrival {delta_result['candidate_arrival_time_local']})."
            ),
            policy_notes=[
                delta_result["policy_explanation"],
                f"Refundable: {'Yes' if refundable else 'No (non-refundable fare)'}",
            ],
            human_confirmed=req.human_confirmed,
            tool_context=tool_context,
        )

        if decision.state == "pending":
            return helper.succeed(
                CommitFlightRebookingResponse(
                    status="confirmation_required",
                    original_booking_id=req.original_booking_id,
                    new_flight_id=req.new_flight_id,
                    net_cost_delta_usd=net_delta,
                    confirmation_pnr=None,
                    approval_prompt=decision.approval_prompt,
                    message=(
                        f"Explicit human approval required before rebooking {req.original_booking_id} "
                        f"to {req.new_flight_id} (net delta: ${net_delta:.2f}, refundable={refundable})."
                    ),
                ),
                override_status="confirmation_required",
            )

        if decision.state == "declined":
            return helper.succeed(
                CommitFlightRebookingResponse(
                    status="declined",
                    original_booking_id=req.original_booking_id,
                    new_flight_id=req.new_flight_id,
                    net_cost_delta_usd=net_delta,
                    confirmation_pnr=None,
                    approval_prompt=None,
                    message=(
                        f"Traveler declined rebooking {req.original_booking_id} onto {req.new_flight_id}. "
                        "Existing booking remains unchanged."
                    ),
                ),
                override_status="declined",
            )

        store = get_memory_store()
        cand_flight = store.get_flight(req.new_flight_id)
        assert cand_flight is not None
        pnr = store.update_flight_booking(
            booking_id=req.original_booking_id,
            new_flight_id=req.new_flight_id,
            new_cabin_class=cand_flight["cabin_class"],
            new_fare_usd=candidate_fare,
        )
        return helper.succeed(
            CommitFlightRebookingResponse(
                status="committed",
                original_booking_id=req.original_booking_id,
                new_flight_id=req.new_flight_id,
                net_cost_delta_usd=net_delta,
                confirmation_pnr=pnr,
                approval_prompt=None,
                message=(
                    f"Rebooking committed for {req.original_booking_id} onto {req.new_flight_id} "
                    f"(PNR: {pnr}, net delta: ${net_delta:.2f})."
                ),
            ),
            override_status="committed",
        )


def cancel_hotel_reservation_with_penalty(
    reservation_id: str,
    reason: str,
    human_confirmed: bool | None = None,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Cancel a synthetic hotel reservation after explicit human confirmation of cancellation fees.

    HIGH-STAKES ACTION: Always call `check_hotel_cancellation_policy` first and verify whether
    `request_hotel_late_checkin` can save the reservation at $0 cost before proposing cancellation.
    This tool ALWAYS pauses for explicit human confirmation before mutating the reservation.

    Args:
        reservation_id: Synthetic hotel reservation ID matching `HTL-XXXX` (e.g., "HTL-9001").
        reason: Brief explanation for the cancellation (3 to 240 chars).
        human_confirmed: Explicit confirmation flag (True=approved, False=declined, None=pause/ask).
        tool_context: Optional ADK ToolContext injected automatically at runtime.

    Returns:
        Schema-validated `CancelHotelReservationResponse` with status `confirmation_required`,
        `declined`, or `canceled`, or a guided `ToolErrorResponse`.
    """
    settings = get_settings()
    with ToolExecutionHelper(
        tool_name="cancel_hotel_reservation_with_penalty",
        intended_action=f"Cancel hotel reservation {reservation_id}",
        tool_args={
            "reservation_id": reservation_id,
            "reason": reason,
            "human_confirmed": human_confirmed,
        },
        tool_context=tool_context,
        span_attributes={"reservation.id": reservation_id},
    ) as helper:
        req, err = helper.validate(
            CancelHotelReservationRequest,
            recovery_instructions=(
                "Provide a valid `HTL-XXXX` reservation ID and a cancellation reason (3-240 chars)."
            ),
        )
        if err is not None:
            return err
        assert req is not None

        store = get_memory_store()
        hotel = store.get_hotel_reservation(req.reservation_id)
        if hotel is None:
            return helper.fail(
                error_code="HOTEL_RESERVATION_NOT_FOUND",
                message=f"Hotel reservation '{req.reservation_id}' was not found.",
                recovery_instructions="Confirm the `HTL-XXXX` reservation ID using `check_hotel_cancellation_policy`.",
                suggested_next_tool="check_hotel_cancellation_policy",
            )

        if hotel["status"] == "canceled":
            return helper.fail(
                error_code="RESERVATION_ALREADY_CANCELED",
                message=f"Hotel reservation '{req.reservation_id}' is already canceled.",
                recovery_instructions="No further cancellation action is needed; inform the traveler.",
            )

        penalty_usd = float(hotel["cancellation_penalty_usd"])
        gate = HitlApprovalGate(require_confirmation_above_usd=settings.require_hitl_above_usd)
        decision = gate.evaluate(
            action_type="cancel_hotel_reservation_with_penalty",
            target_id=req.reservation_id,
            financial_impact_usd=penalty_usd,
            refundable=False,
            summary=(
                f"Cancel {hotel['hotel_name']} ({req.reservation_id}) with a "
                f"${penalty_usd:.2f} cancellation penalty."
            ),
            policy_notes=[
                f"Free cancellation deadline passed: {hotel['free_cancellation_deadline']}",
                f"Late check-in alternative supported until {hotel['late_checkin_max_local']} "
                f"for ${float(hotel['late_checkin_fee_usd']):.2f}.",
            ],
            human_confirmed=req.human_confirmed,
            tool_context=tool_context,
        )

        if decision.state == "pending":
            return helper.succeed(
                CancelHotelReservationResponse(
                    status="confirmation_required",
                    reservation_id=req.reservation_id,
                    hotel_name=hotel["hotel_name"],
                    penalty_usd=penalty_usd,
                    cancellation_reference=None,
                    approval_prompt=decision.approval_prompt,
                    message=(
                        f"Explicit human approval required before canceling {hotel['hotel_name']} "
                        f"({req.reservation_id}) with a ${penalty_usd:.2f} penalty."
                    ),
                ),
                override_status="confirmation_required",
            )

        if decision.state == "declined":
            return helper.succeed(
                CancelHotelReservationResponse(
                    status="declined",
                    reservation_id=req.reservation_id,
                    hotel_name=hotel["hotel_name"],
                    penalty_usd=penalty_usd,
                    cancellation_reference=None,
                    approval_prompt=None,
                    message=(
                        f"Traveler declined canceling {hotel['hotel_name']} ({req.reservation_id}). "
                        "Reservation remains active."
                    ),
                ),
                override_status="declined",
            )

        cancel_ref = store.cancel_hotel_reservation(reservation_id=req.reservation_id)
        return helper.succeed(
            CancelHotelReservationResponse(
                status="canceled",
                reservation_id=req.reservation_id,
                hotel_name=hotel["hotel_name"],
                penalty_usd=penalty_usd,
                cancellation_reference=cancel_ref,
                approval_prompt=None,
                message=(
                    f"Canceled {hotel['hotel_name']} ({req.reservation_id}); reference {cancel_ref}, "
                    f"penalty applied: ${penalty_usd:.2f}."
                ),
            ),
            override_status="canceled",
        )
