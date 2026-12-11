"""Strict Pydantic v2 input/output JSON schemas constraining LLM tool calls."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_IATA_RE = re.compile(r"^[A-Z]{3}$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class StrictSchema(BaseModel):
    """Base model forbidding unexpected fields so tool schemas stay strictly bounded."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ToolErrorResponse(StrictSchema):
    """Guided error response providing actionable recovery instructions back to the LLM."""

    status: Literal["error"] = "error"
    error_code: str = Field(..., description="Machine-readable error category code.")
    message: str = Field(..., description="Concise explanation of why the tool call failed.")
    recovery_instructions: str = Field(
        ...,
        description="Explicit next-step guidance telling the LLM how to recover or retry safely.",
    )
    suggested_next_tool: str | None = Field(
        default=None,
        description="Optional recommended follow-up tool name to call for recovery.",
    )
    details: dict[str, Any] = Field(
        default_factory=dict,
        description="Additional non-sensitive structured diagnostic context.",
    )


class ApprovalPromptPayload(StrictSchema):
    """Structured Human-in-the-Loop (HITL) approval payload for high-stakes actions."""

    approval_request_id: str = Field(..., description="Unique identifier for this HITL gate.")
    action_type: Literal["commit_flight_rebooking", "cancel_hotel_reservation_with_penalty"]
    target_id: str = Field(..., description="Target synthetic booking or reservation identifier.")
    financial_impact_usd: float = Field(..., ge=0.0, description="Net fee, fare delta, or penalty.")
    refundable: bool = Field(..., description="Whether the resulting commitment is refundable.")
    summary: str = Field(..., description="Plain-language summary shown to the human approver.")
    policy_notes: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Flight Search & Disruption Schemas
# ---------------------------------------------------------------------------


class FlightSearchRequest(StrictSchema):
    """Validated input arguments for `search_available_flights`."""

    origin_iata: str = Field(..., description="3-letter uppercase departure airport IATA code.")
    destination_iata: str = Field(..., description="3-letter uppercase arrival airport IATA code.")
    travel_date: str = Field(..., description="Departure date in YYYY-MM-DD format.")
    max_price_usd: float = Field(default=1000.0, gt=0.0, le=5000.0)
    avoid_redeye: bool = Field(default=False)
    allow_nearby_airports: bool = Field(default=False)

    @field_validator("origin_iata", "destination_iata")
    @classmethod
    def _validate_iata(cls, value: str) -> str:
        upper = value.upper()
        if not _IATA_RE.match(upper):
            raise ValueError(
                f"Invalid IATA airport code '{value}'. Expected exactly 3 uppercase letters "
                "(e.g., SFO, BOS, PVD, MHT)."
            )
        return upper

    @field_validator("travel_date")
    @classmethod
    def _validate_date(cls, value: str) -> str:
        if not _ISO_DATE_RE.match(value):
            raise ValueError(f"Invalid travel_date '{value}'. Expected YYYY-MM-DD format.")
        return value


class FlightOption(StrictSchema):
    """Single candidate synthetic flight returned by search."""

    flight_id: str
    airline: str
    origin_iata: str
    destination_iata: str
    travel_date: str
    departure_time_local: str
    arrival_time_local: str
    cabin_class: str
    price_usd: float = Field(..., ge=0.0)
    seats_available: int = Field(..., ge=0)
    is_redeye: bool
    refundable: bool
    weather_waiver_active: bool
    is_nearby_airport_option: bool = False


class FlightSearchResponse(StrictSchema):
    """Structured output for `search_available_flights`."""

    status: Literal["ok"] = "ok"
    searched_airports: list[str]
    total_matches: int = Field(..., ge=0)
    flights: list[FlightOption]


class DisruptionStatusRequest(StrictSchema):
    """Validated input arguments for `fetch_flight_disruption_status`."""

    flight_id: str = Field(..., min_length=3, max_length=16, description="Flight ID e.g. TP-402.")


class DisruptionStatusResponse(StrictSchema):
    """Structured output for `fetch_flight_disruption_status`."""

    status: Literal["ok"] = "ok"
    flight_id: str
    airline: str
    flight_status: Literal["on_time", "delayed", "canceled"]
    disruption_reason: str | None = None
    weather_waiver_active: bool
    waiver_eligible_cabins: list[str] = Field(default_factory=list)
    recommended_action: str


class RebookingCostDeltaRequest(StrictSchema):
    """Validated input arguments for `calculate_rebooking_cost_delta`."""

    original_booking_id: str = Field(..., pattern=r"^FLT-\d{4}$")
    candidate_flight_id: str = Field(..., min_length=3, max_length=16)


class RebookingCostDeltaResponse(StrictSchema):
    """Structured cost and policy breakdown comparing original and candidate flights."""

    status: Literal["ok"] = "ok"
    original_booking_id: str
    original_flight_id: str
    candidate_flight_id: str
    original_fare_usd: float = Field(..., ge=0.0)
    candidate_fare_usd: float = Field(..., ge=0.0)
    weather_waiver_applied: bool
    net_cost_delta_usd: float = Field(..., ge=0.0)
    candidate_refundable: bool
    candidate_arrival_time_local: str
    requires_human_confirmation: bool
    policy_explanation: str


# ---------------------------------------------------------------------------
# Hotel Policy & Late Check-In Schemas
# ---------------------------------------------------------------------------


class HotelPolicyRequest(StrictSchema):
    """Validated input arguments for `check_hotel_cancellation_policy`."""

    reservation_id: str = Field(..., pattern=r"^HTL-\d{4}$")


class HotelPolicyResponse(StrictSchema):
    """Structured hotel cutoff, no-show fee, and late check-in rules."""

    status: Literal["ok"] = "ok"
    reservation_id: str
    hotel_name: str
    checkin_date: str
    reservation_status: str
    standard_checkin_cutoff_local: str
    late_checkin_supported: bool
    late_checkin_max_local: str
    late_checkin_fee_usd: float = Field(..., ge=0.0)
    cancellation_penalty_usd: float = Field(..., ge=0.0)
    free_cancellation_deadline: str
    late_checkin_requested_until: str | None = None


class LateCheckinRequest(StrictSchema):
    """Validated input arguments for `request_hotel_late_checkin`."""

    reservation_id: str = Field(..., pattern=r"^HTL-\d{4}$")
    estimated_arrival_local: str = Field(..., description="Estimated arrival time in HH:MM (24h).")

    @field_validator("estimated_arrival_local")
    @classmethod
    def _validate_hhmm(cls, value: str) -> str:
        if not _TIME_HHMM_RE.match(value):
            raise ValueError(
                f"Invalid estimated_arrival_local '{value}'. Expected 24-hour HH:MM (e.g., 22:15)."
            )
        return value


class LateCheckinResponse(StrictSchema):
    """Structured confirmation for complimentary hotel late check-in protection."""

    status: Literal["ok"] = "ok"
    reservation_id: str
    hotel_name: str
    approved_arrival_until_local: str
    late_checkin_fee_usd: float = Field(..., ge=0.0)
    no_show_penalty_avoided_usd: float = Field(..., ge=0.0)
    message: str


# ---------------------------------------------------------------------------
# High-Stakes HITL Booking & Cancellation Schemas
# ---------------------------------------------------------------------------


class CommitFlightRebookingRequest(StrictSchema):
    """Validated input arguments for `commit_flight_rebooking` (HITL-gated)."""

    original_booking_id: str = Field(..., pattern=r"^FLT-\d{4}$")
    new_flight_id: str = Field(..., min_length=3, max_length=16)
    human_confirmed: bool | None = Field(
        default=None,
        description="Explicit human confirmation flag (True=approved, False=rejected, None=pending).",
    )
    approval_note: str = Field(default="", max_length=240)


class CommitFlightRebookingResponse(StrictSchema):
    """Structured output for `commit_flight_rebooking` covering pause/decline/commit states."""

    status: Literal["committed", "confirmation_required", "declined"]
    original_booking_id: str
    new_flight_id: str
    net_cost_delta_usd: float = Field(..., ge=0.0)
    confirmation_pnr: str | None = None
    approval_prompt: ApprovalPromptPayload | None = None
    message: str


class CancelHotelReservationRequest(StrictSchema):
    """Validated input arguments for `cancel_hotel_reservation_with_penalty` (HITL-gated)."""

    reservation_id: str = Field(..., pattern=r"^HTL-\d{4}$")
    reason: str = Field(..., min_length=3, max_length=240)
    human_confirmed: bool | None = Field(
        default=None,
        description="Explicit human confirmation flag (True=approved, False=rejected, None=pending).",
    )


class CancelHotelReservationResponse(StrictSchema):
    """Structured output for `cancel_hotel_reservation_with_penalty`."""

    status: Literal["canceled", "confirmation_required", "declined"]
    reservation_id: str
    hotel_name: str
    penalty_usd: float = Field(..., ge=0.0)
    cancellation_reference: str | None = None
    approval_prompt: ApprovalPromptPayload | None = None
    message: str


# ---------------------------------------------------------------------------
# Memory & Preference Schemas
# ---------------------------------------------------------------------------


class TravelerPreferencesRequest(StrictSchema):
    """Validated input arguments for `lookup_traveler_preferences`."""

    traveler_id: str = Field(..., min_length=3, max_length=64)
    query: str | None = Field(
        default=None,
        max_length=200,
        description="Optional natural-language query to semantically search past preference notes.",
    )


class TravelerPreferencesResponse(StrictSchema):
    """Structured cross-session traveler preferences and PII-scrubbed memory snippets."""

    status: Literal["ok"] = "ok"
    traveler_id: str
    loyalty_tier: str
    seat_preference: str
    avoid_redeye: bool
    max_flight_budget_usd: float = Field(..., gt=0.0)
    dietary_preference: str
    relevant_memory_notes: list[str] = Field(default_factory=list)


class SavePreferenceNoteRequest(StrictSchema):
    """Validated input arguments for `save_traveler_preference_note`."""

    traveler_id: str = Field(..., min_length=3, max_length=64)
    preference_note: str = Field(..., min_length=3, max_length=500)
    category: Literal["seating", "budget", "schedule", "lodging", "dietary", "general"] = "general"


class SavePreferenceNoteResponse(StrictSchema):
    """Structured confirmation that a PII-scrubbed preference note was queued/stored."""

    status: Literal["ok"] = "ok"
    traveler_id: str
    category: str
    redacted_note_stored: str
    pii_items_redacted: int = Field(..., ge=0)


class PolicySelfEvalOutput(StrictSchema):
    """Structured JSON output schema enforced on `policy_self_eval_agent`."""

    approved: bool = Field(..., description="True when the recovery plan satisfies all policy rules.")
    policy_checks_passed: list[str] = Field(default_factory=list)
    violations_corrected: list[str] = Field(default_factory=list)
    verified_recovery_plan: str = Field(
        ..., description="Traveler-ready recovery recommendation verified against safety policies."
    )


def export_tool_json_schemas() -> dict[str, dict[str, Any]]:
    """Export explicit JSON Schema definitions for all tool inputs and outputs."""
    schema_pairs: dict[str, tuple[type[BaseModel], type[BaseModel]]] = {
        "search_available_flights": (FlightSearchRequest, FlightSearchResponse),
        "fetch_flight_disruption_status": (DisruptionStatusRequest, DisruptionStatusResponse),
        "calculate_rebooking_cost_delta": (RebookingCostDeltaRequest, RebookingCostDeltaResponse),
        "check_hotel_cancellation_policy": (HotelPolicyRequest, HotelPolicyResponse),
        "request_hotel_late_checkin": (LateCheckinRequest, LateCheckinResponse),
        "commit_flight_rebooking": (CommitFlightRebookingRequest, CommitFlightRebookingResponse),
        "cancel_hotel_reservation_with_penalty": (
            CancelHotelReservationRequest,
            CancelHotelReservationResponse,
        ),
        "lookup_traveler_preferences": (TravelerPreferencesRequest, TravelerPreferencesResponse),
        "save_traveler_preference_note": (SavePreferenceNoteRequest, SavePreferenceNoteResponse),
    }
    return {
        tool_name: {
            "input_schema": req_model.model_json_schema(),
            "output_schema": resp_model.model_json_schema(),
            "error_schema": ToolErrorResponse.model_json_schema(),
        }
        for tool_name, (req_model, resp_model) in schema_pairs.items()
    }
