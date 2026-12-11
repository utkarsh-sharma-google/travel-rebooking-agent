"""Hotel cancellation policy inspection and complimentary late check-in protection tools."""

from typing import Any

from google.adk.tools.tool_context import ToolContext

from travel_rebooking_agent.memory.persistent_store import get_memory_store
from travel_rebooking_agent.models.schemas import (
    HotelPolicyRequest,
    HotelPolicyResponse,
    LateCheckinRequest,
    LateCheckinResponse,
)
from travel_rebooking_agent.tools.helpers import ToolExecutionHelper


def check_hotel_cancellation_policy(
    reservation_id: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Inspect a synthetic hotel reservation's check-in cutoff, no-show penalty, and late check-in policy.

    Call this tool in parallel with flight disruption lookup whenever an arrival delay might
    push check-in past the hotel's standard cutoff time.

    Args:
        reservation_id: Synthetic hotel reservation ID matching `HTL-XXXX` (e.g., "HTL-9001").
        tool_context: Optional ADK ToolContext injected automatically at runtime.

    Returns:
        Schema-validated `HotelPolicyResponse` dict with cutoff time, `cancellation_penalty_usd`,
        and `late_checkin_max_local`, or a guided `ToolErrorResponse`.
    """
    with ToolExecutionHelper(
        tool_name="check_hotel_cancellation_policy",
        intended_action=f"Check cancellation and late check-in policy for {reservation_id}",
        tool_args={"reservation_id": reservation_id},
        tool_context=tool_context,
        span_attributes={"reservation.id": reservation_id},
    ) as helper:
        req, err = helper.validate(
            HotelPolicyRequest,
            recovery_instructions=(
                "Hotel reservation IDs must match `HTL-XXXX` (e.g., HTL-9001). Do not pass "
                "flight booking IDs (`FLT-*`) to this tool."
            ),
        )
        if err is not None:
            return err
        assert req is not None

        hotel = get_memory_store().get_hotel_reservation(req.reservation_id)
        if hotel is None:
            return helper.fail(
                error_code="HOTEL_RESERVATION_NOT_FOUND",
                message=f"Hotel reservation '{req.reservation_id}' was not found.",
                recovery_instructions=(
                    "Ask the traveler to double-check their `HTL-XXXX` confirmation code before "
                    "retrying `check_hotel_cancellation_policy`."
                ),
            )

        return helper.succeed(
            HotelPolicyResponse(
                reservation_id=hotel["reservation_id"],
                hotel_name=hotel["hotel_name"],
                checkin_date=hotel["checkin_date"],
                reservation_status=hotel["status"],
                standard_checkin_cutoff_local=hotel["standard_checkin_cutoff_local"],
                late_checkin_supported=bool(hotel["late_checkin_supported"]),
                late_checkin_max_local=hotel["late_checkin_max_local"],
                late_checkin_fee_usd=float(hotel["late_checkin_fee_usd"]),
                cancellation_penalty_usd=float(hotel["cancellation_penalty_usd"]),
                free_cancellation_deadline=hotel["free_cancellation_deadline"],
                late_checkin_requested_until=hotel.get("late_checkin_requested_until"),
            )
        )


def request_hotel_late_checkin(
    reservation_id: str,
    estimated_arrival_local: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Request complimentary late check-in to protect a hotel reservation from a no-show penalty.

    Use this low-risk protective tool when a rebooked flight arrives after the hotel's standard
    cutoff time but before `late_checkin_max_local`, and `late_checkin_fee_usd == 0.0`.

    Args:
        reservation_id: Synthetic hotel reservation ID matching `HTL-XXXX` (e.g., "HTL-9001").
        estimated_arrival_local: Expected hotel arrival time in 24-hour `HH:MM` format (e.g., "22:30").
        tool_context: Optional ADK ToolContext injected automatically at runtime.

    Returns:
        Schema-validated `LateCheckinResponse` dict confirming room protection, or a guided
        `ToolErrorResponse` if the arrival exceeds the property's late check-in window.
    """
    with ToolExecutionHelper(
        tool_name="request_hotel_late_checkin",
        intended_action=f"Request late check-in until {estimated_arrival_local} for {reservation_id}",
        tool_args={
            "reservation_id": reservation_id,
            "estimated_arrival_local": estimated_arrival_local,
        },
        tool_context=tool_context,
        span_attributes={"reservation.id": reservation_id, "arrival.local": estimated_arrival_local},
    ) as helper:
        req, err = helper.validate(
            LateCheckinRequest,
            recovery_instructions=(
                "Supply a valid `HTL-XXXX` reservation ID and 24-hour `HH:MM` arrival time "
                "(for example, '22:15')."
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
                recovery_instructions="Call `check_hotel_cancellation_policy` with a verified `HTL-XXXX` ID first.",
                suggested_next_tool="check_hotel_cancellation_policy",
            )

        if hotel["status"] != "confirmed":
            return helper.fail(
                error_code="RESERVATION_NOT_ACTIVE",
                message=f"Hotel reservation '{req.reservation_id}' has status '{hotel['status']}'.",
                recovery_instructions="Inform the traveler that late check-in cannot be requested on an inactive reservation.",
            )

        max_window = hotel["late_checkin_max_local"]
        if not hotel["late_checkin_supported"] or req.estimated_arrival_local > max_window:
            return helper.fail(
                error_code="LATE_CHECKIN_WINDOW_EXCEEDED",
                message=(
                    f"Arrival time {req.estimated_arrival_local} exceeds {hotel['hotel_name']}'s "
                    f"maximum late check-in cutoff ({max_window})."
                ),
                recovery_instructions=(
                    "Recommend an earlier flight option from `search_available_flights`, or ask "
                    "the traveler whether they wish to proceed with `cancel_hotel_reservation_with_penalty` "
                    "(requires explicit HITL confirmation)."
                ),
                suggested_next_tool="search_available_flights",
                details={"late_checkin_max_local": max_window},
            )

        store.set_hotel_late_checkin(
            reservation_id=req.reservation_id,
            arrival_local=req.estimated_arrival_local,
        )
        return helper.succeed(
            LateCheckinResponse(
                reservation_id=hotel["reservation_id"],
                hotel_name=hotel["hotel_name"],
                approved_arrival_until_local=req.estimated_arrival_local,
                late_checkin_fee_usd=float(hotel["late_checkin_fee_usd"]),
                no_show_penalty_avoided_usd=float(hotel["cancellation_penalty_usd"]),
                message=(
                    f"Complimentary late check-in confirmed at {hotel['hotel_name']} until "
                    f"{req.estimated_arrival_local}; avoided ${float(hotel['cancellation_penalty_usd']):.2f} "
                    "no-show penalty."
                ),
            )
        )
