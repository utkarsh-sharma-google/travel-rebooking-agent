"""Flight search, disruption inspection, and rebooking cost-delta calculation tools."""

from typing import Any

from google.adk.tools.tool_context import ToolContext

from travel_rebooking_agent.config.settings import get_settings
from travel_rebooking_agent.memory.persistent_store import get_memory_store
from travel_rebooking_agent.models.schemas import (
    DisruptionStatusRequest,
    DisruptionStatusResponse,
    FlightOption,
    FlightSearchRequest,
    FlightSearchResponse,
    RebookingCostDeltaRequest,
    RebookingCostDeltaResponse,
)
from travel_rebooking_agent.tools.helpers import FarePolicyCalculator, ToolExecutionHelper


def search_available_flights(
    origin_iata: str,
    destination_iata: str,
    travel_date: str,
    max_price_usd: float = 1000.0,
    avoid_redeye: bool = False,
    allow_nearby_airports: bool = False,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Search synthetic flights matching route, date, budget, and red-eye constraints.

    Use this tool when planning a new trip or finding replacement flights after a disruption.
    Do NOT use this tool to commit a booking; use `commit_flight_rebooking` after comparing
    cost deltas and obtaining traveler confirmation.

    Args:
        origin_iata: 3-letter uppercase departure airport IATA code (e.g., "SFO").
        destination_iata: 3-letter uppercase arrival airport IATA code (e.g., "BOS").
        travel_date: Travel date in strict YYYY-MM-DD format (e.g., "2026-06-15").
        max_price_usd: Maximum one-way fare ceiling in USD (must be > 0 and <= 5000).
        avoid_redeye: If True, excludes overnight red-eye flights departing late at night.
        allow_nearby_airports: If True, expands search to nearby regional airports
            (e.g., PVD and MHT when searching for BOS) for recovery options.
        tool_context: Optional ADK ToolContext injected automatically at runtime.

    Returns:
        Schema-validated `FlightSearchResponse` dict on success, or a guided
        `ToolErrorResponse` dict with `error_code` and `recovery_instructions` if inputs are
        invalid or zero seats match.
    """
    raw_args = {
        "origin_iata": origin_iata,
        "destination_iata": destination_iata,
        "travel_date": travel_date,
        "max_price_usd": max_price_usd,
        "avoid_redeye": avoid_redeye,
        "allow_nearby_airports": allow_nearby_airports,
    }
    with ToolExecutionHelper(
        tool_name="search_available_flights",
        intended_action=f"Search flights {origin_iata}->{destination_iata} on {travel_date}",
        tool_args=raw_args,
        tool_context=tool_context,
    ) as helper:
        req, err = helper.validate(
            FlightSearchRequest,
            recovery_instructions=(
                "Fix invalid fields and retry `search_available_flights`. Use 3-letter "
                "uppercase IATA airport codes (e.g., SFO, BOS, PVD, MHT) and YYYY-MM-DD dates."
            ),
        )
        if err is not None:
            return err
        assert req is not None

        store = get_memory_store()
        valid_airports = store.get_valid_airports()
        for code, field_name in (
            (req.origin_iata, "origin_iata"),
            (req.destination_iata, "destination_iata"),
        ):
            if valid_airports and code not in valid_airports:
                return helper.fail(
                    error_code="UNKNOWN_AIRPORT_CODE",
                    message=f"Airport code '{code}' for `{field_name}` is not in the synthetic network.",
                    recovery_instructions=(
                        f"Ask the traveler to confirm their airport or retry using one of the "
                        f"supported IATA codes: {', '.join(sorted(valid_airports))}."
                    ),
                    suggested_next_tool="search_available_flights",
                    details={"supported_airports": sorted(valid_airports)},
                )

        searched_airports = [req.destination_iata]
        nearby = store.get_nearby_airports(req.destination_iata)
        if req.allow_nearby_airports:
            searched_airports.extend(nearby)

        matches = store.search_flights(
            origin_iata=req.origin_iata,
            destination_airports=searched_airports,
            travel_date=req.travel_date,
            max_price_usd=req.max_price_usd,
            avoid_redeye=req.avoid_redeye,
        )

        if not matches:
            nearby_hint = (
                f"Retry `search_available_flights` with `allow_nearby_airports=True` to include "
                f"nearby airports ({', '.join(nearby)}), "
                if nearby and not req.allow_nearby_airports
                else ""
            )
            return helper.fail(
                error_code="NO_FLIGHTS_AVAILABLE",
                message=(
                    f"No available non-canceled flights found from {req.origin_iata} to "
                    f"{', '.join(searched_airports)} on {req.travel_date} under ${req.max_price_usd:.2f}."
                ),
                recovery_instructions=(
                    f"{nearby_hint}or check weather waiver eligibility via "
                    "`fetch_flight_disruption_status` (waiver-covered economy rebookings may have "
                    "$0 net delta even if list price exceeds budget), or ask the traveler whether "
                    "to relax `max_price_usd` or `avoid_redeye`."
                ),
                suggested_next_tool=(
                    "search_available_flights"
                    if nearby and not req.allow_nearby_airports
                    else "fetch_flight_disruption_status"
                ),
                details={"nearby_airports_available": nearby},
            )

        flight_options = [
            FlightOption(
                flight_id=row["flight_id"],
                airline=row["airline"],
                origin_iata=row["origin_iata"],
                destination_iata=row["destination_iata"],
                travel_date=row["travel_date"],
                departure_time_local=row["departure_time_local"],
                arrival_time_local=row["arrival_time_local"],
                cabin_class=row["cabin_class"],
                price_usd=row["price_usd"],
                seats_available=row["seats_available"],
                is_redeye=row["is_redeye"],
                refundable=row["refundable"],
                weather_waiver_active=row["weather_waiver_active"],
                is_nearby_airport_option=(row["destination_iata"] != req.destination_iata),
            )
            for row in matches
        ]
        return helper.succeed(
            FlightSearchResponse(
                searched_airports=searched_airports,
                total_matches=len(flight_options),
                flights=flight_options,
            )
        )


def fetch_flight_disruption_status(
    flight_id: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Retrieve live synthetic disruption status and airline weather-waiver eligibility for a flight.

    Call this tool immediately when a traveler reports a delay or cancellation to confirm whether
    a weather waiver waives fare differences for same-cabin rebooking.

    Args:
        flight_id: Synthetic flight identifier such as "TP-402".
        tool_context: Optional ADK ToolContext injected automatically at runtime.

    Returns:
        Schema-validated `DisruptionStatusResponse` dict containing disruption reason,
        `weather_waiver_active`, and `waiver_eligible_cabins`, or a guided `ToolErrorResponse`.
    """
    with ToolExecutionHelper(
        tool_name="fetch_flight_disruption_status",
        intended_action=f"Inspect disruption status and waiver rules for flight {flight_id}",
        tool_args={"flight_id": flight_id},
        tool_context=tool_context,
        span_attributes={"flight.id": flight_id},
    ) as helper:
        req, err = helper.validate(
            DisruptionStatusRequest,
            recovery_instructions="Provide a valid synthetic flight ID formatted like 'TP-402' and retry.",
        )
        if err is not None:
            return err
        assert req is not None

        flight = get_memory_store().get_flight(req.flight_id)
        if flight is None:
            return helper.fail(
                error_code="FLIGHT_NOT_FOUND",
                message=f"Flight '{req.flight_id}' does not exist in the synthetic schedule.",
                recovery_instructions=(
                    "Ask the traveler to confirm the flight number (e.g., TP-402) or run "
                    "`search_available_flights` for their route and date."
                ),
                suggested_next_tool="search_available_flights",
            )

        if flight["status"] == "canceled":
            recommended = (
                "Flight is canceled with active weather waiver for eligible cabins. Search "
                "replacement flights and call `calculate_rebooking_cost_delta` to compare $0 "
                "waiver options vs. paid upgrades."
                if flight["weather_waiver_active"]
                else "Flight is canceled without a waiver. Compare replacement fares and confirm "
                "any fare delta with the traveler before rebooking."
            )
        else:
            recommended = f"Flight is currently {flight['status']}; no urgent rebooking required."

        return helper.succeed(
            DisruptionStatusResponse(
                flight_id=flight["flight_id"],
                airline=flight["airline"],
                flight_status=flight["status"],
                disruption_reason=flight["disruption_reason"],
                weather_waiver_active=flight["weather_waiver_active"],
                waiver_eligible_cabins=flight["waiver_eligible_cabins"],
                recommended_action=recommended,
            )
        )


def calculate_rebooking_cost_delta(
    original_booking_id: str,
    candidate_flight_id: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Calculate exact net fare difference, waiver application, and HITL requirements for rebooking.

    Always call this tool BEFORE proposing or committing a rebooking so the traveler sees the
    exact net dollar impact and refundability trade-off.

    Args:
        original_booking_id: Existing synthetic flight booking ID matching `FLT-XXXX` (e.g., "FLT-1001").
        candidate_flight_id: Target replacement flight ID (e.g., "TP-410" or "TP-412").
        tool_context: Optional ADK ToolContext injected automatically at runtime.

    Returns:
        Schema-validated `RebookingCostDeltaResponse` dict with exact `net_cost_delta_usd`,
        `weather_waiver_applied`, and `requires_human_confirmation`, or a guided `ToolErrorResponse`.
    """
    settings = get_settings()
    with ToolExecutionHelper(
        tool_name="calculate_rebooking_cost_delta",
        intended_action=f"Calculate rebooking cost delta for {original_booking_id} -> {candidate_flight_id}",
        tool_args={
            "original_booking_id": original_booking_id,
            "candidate_flight_id": candidate_flight_id,
        },
        tool_context=tool_context,
        span_attributes={"booking.id": original_booking_id, "candidate.flight_id": candidate_flight_id},
    ) as helper:
        req, err = helper.validate(
            RebookingCostDeltaRequest,
            recovery_instructions=(
                "Ensure `original_booking_id` follows the `FLT-XXXX` pattern (e.g., FLT-1001) "
                "and `candidate_flight_id` is a valid flight ID from `search_available_flights`."
            ),
            suggested_next_tool="search_available_flights",
        )
        if err is not None:
            return err
        assert req is not None

        store = get_memory_store()
        booking = store.get_flight_booking(req.original_booking_id)
        if booking is None:
            return helper.fail(
                error_code="BOOKING_NOT_FOUND",
                message=f"Flight booking '{req.original_booking_id}' was not found.",
                recovery_instructions=(
                    "Verify the booking prefix is `FLT-` (not `HTL-`) and ask the traveler to "
                    "confirm their flight booking reference."
                ),
            )

        orig_flight = store.get_flight(booking["flight_id"])
        cand_flight = store.get_flight(req.candidate_flight_id)
        if cand_flight is None:
            return helper.fail(
                error_code="CANDIDATE_FLIGHT_NOT_FOUND",
                message=f"Candidate flight '{req.candidate_flight_id}' was not found.",
                recovery_instructions="Run `search_available_flights` to obtain a valid available flight ID first.",
                suggested_next_tool="search_available_flights",
            )

        if cand_flight["status"] == "canceled" or cand_flight["seats_available"] <= 0:
            return helper.fail(
                error_code="CANDIDATE_FLIGHT_UNAVAILABLE",
                message=f"Flight '{req.candidate_flight_id}' has no available seats or is canceled.",
                recovery_instructions=(
                    "Call `search_available_flights` (optionally with `allow_nearby_airports=True`) "
                    "to select an active flight with open seats."
                ),
                suggested_next_tool="search_available_flights",
            )

        orig_fare = float(booking["original_fare_usd"])
        fare_eval = FarePolicyCalculator.evaluate_rebooking_delta(
            original_fare_usd=orig_fare,
            orig_flight=orig_flight,
            cand_flight=cand_flight,
            require_hitl_above_usd=settings.require_hitl_above_usd,
        )
        return helper.succeed(
            RebookingCostDeltaResponse(
                original_booking_id=booking["booking_id"],
                original_flight_id=booking["flight_id"],
                candidate_flight_id=cand_flight["flight_id"],
                original_fare_usd=orig_fare,
                candidate_fare_usd=float(cand_flight["price_usd"]),
                weather_waiver_applied=fare_eval.weather_waiver_applied,
                net_cost_delta_usd=fare_eval.net_cost_delta_usd,
                candidate_refundable=bool(cand_flight["refundable"]),
                candidate_arrival_time_local=cand_flight["arrival_time_local"],
                requires_human_confirmation=fare_eval.requires_human_confirmation,
                policy_explanation=fare_eval.policy_explanation,
            )
        )
