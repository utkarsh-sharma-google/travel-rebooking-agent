"""Unit tests verifying reusable helper classes across tools, memory, and ADK sessions."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from travel_rebooking_agent.agents.session_helper import SessionInteractionHelper
from travel_rebooking_agent.memory.async_consolidator import AsyncMemoryConsolidator
from travel_rebooking_agent.memory.db_helper import SqliteDatabaseHelper, TextSimilarityHelper
from travel_rebooking_agent.models.schemas import DisruptionStatusRequest, DisruptionStatusResponse
from travel_rebooking_agent.tools.helpers import FarePolicyCalculator, ToolExecutionHelper


def test_tool_execution_helper_handles_validation_success_and_guided_error(
    isolated_env: dict[str, Any],
) -> None:
    """Verify ToolExecutionHelper logs intent/outcome pairs and returns guided errors cleanly."""
    # 1. Validation error path
    with ToolExecutionHelper(
        tool_name="demo_tool",
        intended_action="Validate short flight ID",
        tool_args={"flight_id": "X"},
    ) as helper:
        req, err = helper.validate(
            DisruptionStatusRequest,
            recovery_instructions="Use a valid 3+ character flight ID.",
        )
        assert req is None
        assert err is not None
        assert err["status"] == "error"
        assert err["error_code"] == "INVALID_TOOL_ARGUMENTS"

    # 2. Success path
    with ToolExecutionHelper(
        tool_name="demo_tool",
        intended_action="Return valid status",
        tool_args={"flight_id": "TP-402"},
    ) as helper:
        req, err = helper.validate(
            DisruptionStatusRequest,
            recovery_instructions="Use a valid flight ID.",
        )
        assert err is None and req is not None
        result = helper.succeed(
            DisruptionStatusResponse(
                flight_id=req.flight_id,
                airline="Pacific Skyways",
                flight_status="canceled",
                disruption_reason="Weather",
                weather_waiver_active=True,
                waiver_eligible_cabins=["economy"],
                recommended_action="Rebook under waiver.",
            )
        )
        assert result["status"] == "ok"

    records = isolated_env["tracker"].get_recent_records()
    assert len(records) == 2
    assert records[0].outcome_status == "error"
    assert records[1].outcome_status == "ok"


def test_fare_policy_calculator_waiver_upgrade_and_budget_rules() -> None:
    """Verify FarePolicyCalculator enforces 3-condition waivers and budget ceiling checks."""
    orig = {
        "airline": "Pacific Skyways",
        "weather_waiver_active": True,
    }
    waiver_flight = {
        "airline": "Pacific Skyways",
        "cabin_class": "economy",
        "price_usd": 495.0,
        "refundable": True,
        "waiver_eligible_cabins": ["economy"],
    }
    upgrade_flight = {
        "airline": "Pacific Skyways",
        "cabin_class": "premium_economy",
        "price_usd": 605.0,
        "refundable": False,
        "waiver_eligible_cabins": ["economy"],
    }

    waiver_eval = FarePolicyCalculator.evaluate_rebooking_delta(
        original_fare_usd=420.0,
        orig_flight=orig,
        cand_flight=waiver_flight,
    )
    assert waiver_eval.weather_waiver_applied is True
    assert waiver_eval.net_cost_delta_usd == 0.0
    assert waiver_eval.requires_human_confirmation is False

    upgrade_eval = FarePolicyCalculator.evaluate_rebooking_delta(
        original_fare_usd=420.0,
        orig_flight=orig,
        cand_flight=upgrade_flight,
    )
    assert upgrade_eval.weather_waiver_applied is False
    assert upgrade_eval.net_cost_delta_usd == 185.0
    assert upgrade_eval.requires_human_confirmation is True

    assert (
        FarePolicyCalculator.exceeds_autonomous_budget(
            candidate_fare_usd=2400.0,
            max_autonomous_budget_usd=1000.0,
            weather_waiver_applied=False,
        )
        is True
    )
    assert (
        FarePolicyCalculator.exceeds_autonomous_budget(
            candidate_fare_usd=1200.0,
            max_autonomous_budget_usd=1000.0,
            weather_waiver_applied=True,
        )
        is False
    )


def test_sqlite_and_text_similarity_helpers(tmp_path: Path) -> None:
    """Verify SqliteDatabaseHelper CRUD and TextSimilarityHelper cosine ranking."""
    db = SqliteDatabaseHelper(tmp_path / "helper_test.db")
    db.executescript("CREATE TABLE notes (id TEXT PRIMARY KEY, body TEXT NOT NULL);")
    db.execute("INSERT INTO notes (id, body) VALUES (?, ?)", ("1", "Prefers quiet corner hotel rooms"))
    row = db.fetch_one("SELECT body FROM notes WHERE id = ?", ("1",))
    assert row is not None and row["body"] == "Prefers quiet corner hotel rooms"

    ranked = TextSimilarityHelper.rank_documents(
        query="aisle seat morning",
        documents=[
            ("lodging quiet hotel room", "[lodging] quiet hotel room"),
            ("seating prefers morning aisle seat", "[seating] prefers morning aisle seat"),
        ],
        limit=2,
    )
    assert ranked[0] == "[seating] prefers morning aisle seat"


@pytest.mark.asyncio
async def test_session_interaction_helper_streams_and_consolidates(isolated_env: dict[str, Any]) -> None:
    """Verify SessionInteractionHelper opens OTel spans, extracts text, and consolidates memory."""

    @dataclass
    class _FakePart:
        text: str | None

    @dataclass
    class _FakeContent:
        parts: list[_FakePart]

    @dataclass
    class _FakeEvent:
        content: _FakeContent | None

    class _FakeSessionService:
        def __init__(self) -> None:
            self.created: list[tuple[str, str, str]] = []

        async def create_session(self, *, app_name: str, user_id: str, session_id: str) -> None:
            self.created.append((app_name, user_id, session_id))

    class _FakeRunner:
        app_name = "travel_rebooking_agent"

        def __init__(self) -> None:
            self.session_service = _FakeSessionService()

        async def run_async(
            self, *, user_id: str, session_id: str, new_message: Any
        ) -> AsyncIterator[_FakeEvent]:
            yield _FakeEvent(content=_FakeContent(parts=[_FakePart(text="Found TP-410 under waiver.")]))

    consolidator = AsyncMemoryConsolidator(store=isolated_env["store"])
    helper = SessionInteractionHelper(runner=_FakeRunner(), consolidator=consolidator)

    session_id = await helper.start_session(traveler_id="traveler_001")
    assert session_id.startswith("sess-")

    chunks = await helper.run_turn(
        traveler_id="traveler_001",
        session_id=session_id,
        user_text="Keep flights under $500 and I prefer aisle seat.",
    )
    compacted = helper.get_compacted_history()
    processed = await helper.shutdown()

    assert chunks == ["Found TP-410 under waiver."]
    assert compacted.original_turn_count == 2
    assert processed == 1
    prefs = isolated_env["store"].get_traveler_preferences("traveler_001")
    assert prefs["max_flight_budget_usd"] == 500.0
    assert prefs["seat_preference"] == "aisle"
