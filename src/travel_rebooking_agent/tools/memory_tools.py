"""Persistent traveler preference retrieval and PII-scrubbed memory note tools."""

from typing import Any

from google.adk.tools.tool_context import ToolContext

from travel_rebooking_agent.memory.persistent_store import get_memory_store
from travel_rebooking_agent.models.schemas import (
    SavePreferenceNoteRequest,
    SavePreferenceNoteResponse,
    TravelerPreferencesRequest,
    TravelerPreferencesResponse,
)
from travel_rebooking_agent.tools.helpers import ToolExecutionHelper


def lookup_traveler_preferences(
    traveler_id: str,
    query: str | None = None,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Retrieve persistent traveler preferences and semantically relevant PII-scrubbed memory notes.

    Call this tool at the start of trip planning or disruption recovery so recommendations honor
    saved seat, budget, dietary, and red-eye constraints from previous sessions.

    Args:
        traveler_id: Synthetic traveler identifier (e.g., "traveler_001").
        query: Optional search query to retrieve the most relevant historical preference notes.
        tool_context: Optional ADK ToolContext injected automatically at runtime.

    Returns:
        Schema-validated `TravelerPreferencesResponse` dict, or a guided `ToolErrorResponse`.
    """
    with ToolExecutionHelper(
        tool_name="lookup_traveler_preferences",
        intended_action=f"Load persistent preferences for {traveler_id}",
        tool_args={"traveler_id": traveler_id, "query": query},
        tool_context=tool_context,
        span_attributes={"traveler.id": traveler_id},
    ) as helper:
        req, err = helper.validate(
            TravelerPreferencesRequest,
            recovery_instructions="Provide a valid synthetic `traveler_id` (e.g., 'traveler_001').",
        )
        if err is not None:
            return err
        assert req is not None

        store = get_memory_store()
        prefs = store.get_traveler_preferences(req.traveler_id)
        if prefs is None:
            return helper.fail(
                error_code="TRAVELER_PROFILE_NOT_FOUND",
                message=f"No persistent profile exists for traveler '{req.traveler_id}'.",
                recovery_instructions=(
                    "Proceed with default neutral preferences and ask the traveler for their "
                    "budget cap and seating preference, then persist them via "
                    "`save_traveler_preference_note`."
                ),
                suggested_next_tool="save_traveler_preference_note",
            )

        notes = store.search_memory_notes(traveler_id=req.traveler_id, query=req.query, limit=5)
        return helper.succeed(
            TravelerPreferencesResponse(
                traveler_id=prefs["traveler_id"],
                loyalty_tier=prefs["loyalty_tier"],
                seat_preference=prefs["seat_preference"],
                avoid_redeye=bool(prefs["avoid_redeye"]),
                max_flight_budget_usd=float(prefs["max_flight_budget_usd"]),
                dietary_preference=prefs["dietary_preference"],
                relevant_memory_notes=notes,
            )
        )


def save_traveler_preference_note(
    traveler_id: str,
    preference_note: str,
    category: str = "general",
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Persist a durable traveler preference note after actively redacting any embedded PII.

    Use this tool when the traveler explicitly asks to remember a preference across future trips.
    All emails, phone numbers, passports, cards, and addresses are automatically scrubbed prior
    to database storage.

    Args:
        traveler_id: Synthetic traveler identifier (e.g., "traveler_001").
        preference_note: Natural-language preference note to persist across sessions.
        category: One of "seating", "budget", "schedule", "lodging", "dietary", or "general".
        tool_context: Optional ADK ToolContext injected automatically at runtime.

    Returns:
        Schema-validated `SavePreferenceNoteResponse` dict confirming the redacted stored text.
    """
    with ToolExecutionHelper(
        tool_name="save_traveler_preference_note",
        intended_action=f"Store PII-scrubbed {category} preference note for {traveler_id}",
        tool_args={
            "traveler_id": traveler_id,
            "preference_note": preference_note,
            "category": category,
        },
        tool_context=tool_context,
        span_attributes={"traveler.id": traveler_id},
    ) as helper:
        req, err = helper.validate(
            SavePreferenceNoteRequest,
            recovery_instructions=(
                "Use a supported category (seating, budget, schedule, lodging, dietary, general) "
                "and a non-empty note up to 500 characters."
            ),
        )
        if err is not None:
            return err
        assert req is not None

        redacted_note, pii_count = get_memory_store().add_memory_note(
            traveler_id=req.traveler_id,
            category=req.category,
            note_text=req.preference_note,
        )
        return helper.succeed(
            SavePreferenceNoteResponse(
                traveler_id=req.traveler_id,
                category=req.category,
                redacted_note_stored=redacted_note,
                pii_items_redacted=pii_count,
            )
        )
