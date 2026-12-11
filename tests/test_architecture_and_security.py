"""Architecture, ADK topology, schema strictness, and secret management verification tests."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from google.adk.agents import LlmAgent, ParallelAgent, SequentialAgent

from travel_rebooking_agent.agents.app import build_adk_app
from travel_rebooking_agent.agents.model_router import ModelRouter, TaskComplexityTier
from travel_rebooking_agent.config.secrets import SecretProvider, is_placeholder_secret
from travel_rebooking_agent.config.settings import PROJECT_ROOT, Settings
from travel_rebooking_agent.guardrails.policy_plugin import PolicyGuardrailPlugin
from travel_rebooking_agent.models.schemas import PolicySelfEvalOutput, export_tool_json_schemas
from travel_rebooking_agent.observability.intent_outcome import ObservabilityPlugin
from travel_rebooking_agent.tools import (
    calculate_rebooking_cost_delta,
    cancel_hotel_reservation_with_penalty,
    check_hotel_cancellation_policy,
    commit_flight_rebooking,
    fetch_flight_disruption_status,
    lookup_traveler_preferences,
    request_hotel_late_checkin,
    save_traveler_preference_note,
    search_available_flights,
)


def test_multi_agent_topology_and_strategic_model_routing(isolated_env: dict[str, Any]) -> None:
    """Verify ADK App wires Coordinator -> Sequential -> Parallel, Pro/Flash routing, and plugins."""
    settings: Settings = isolated_env["settings"]
    app = build_adk_app(settings)

    assert app.name == "travel_rebooking_agent"
    assert app.events_compaction_config is not None
    assert app.events_compaction_config.compaction_interval == settings.compaction_interval
    assert app.resumability_config is not None
    assert app.resumability_config.is_resumable is True

    plugin_types = {type(p) for p in app.plugins}
    assert PolicyGuardrailPlugin in plugin_types
    assert ObservabilityPlugin in plugin_types

    coordinator = app.root_agent
    assert isinstance(coordinator, LlmAgent)
    assert coordinator.model == "gemini-2.5-flash"

    sub_map = {agent.name: agent for agent in coordinator.sub_agents}
    assert "recovery_planning_pipeline" in sub_map
    assert "booking_execution_agent" in sub_map

    pipeline = sub_map["recovery_planning_pipeline"]
    assert isinstance(pipeline, SequentialAgent)
    pipe_map = {agent.name: agent for agent in pipeline.sub_agents}
    assert isinstance(pipe_map["disruption_research_parallel"], ParallelAgent)

    # Verify Strategic Model Routing: Flash for fast tasks, Pro for complex planning
    optimizer = pipe_map["itinerary_optimizer_agent"]
    critic = pipe_map["policy_self_eval_agent"]
    assert isinstance(optimizer, LlmAgent)
    assert isinstance(critic, LlmAgent)
    assert optimizer.model == "gemini-2.5-pro"
    assert critic.model == "gemini-2.5-flash"
    assert critic.output_schema is PolicySelfEvalOutput

    router = ModelRouter(settings)
    assert router.select_model(TaskComplexityTier.COMPLEX_PLANNING) == "gemini-2.5-pro"
    assert router.select_model(TaskComplexityTier.PARALLEL_LOOKUP) == "gemini-2.5-flash"


def test_all_tools_have_comprehensive_docstrings_and_strict_json_schemas() -> None:
    """Verify every tool has descriptive naming, full docstrings, and extra-forbidden JSON schemas."""
    all_tools = [
        search_available_flights,
        fetch_flight_disruption_status,
        calculate_rebooking_cost_delta,
        check_hotel_cancellation_policy,
        request_hotel_late_checkin,
        commit_flight_rebooking,
        cancel_hotel_reservation_with_penalty,
        lookup_traveler_preferences,
        save_traveler_preference_note,
    ]
    for fn in all_tools:
        doc = fn.__doc__ or ""
        assert len(doc.strip()) >= 120, f"Tool {fn.__name__} docstring is too brief"
        assert "Args:" in doc and "Returns:" in doc, f"Tool {fn.__name__} missing Args/Returns"

    schemas = export_tool_json_schemas()
    assert len(schemas) == len(all_tools)
    for name, bundle in schemas.items():
        assert bundle["input_schema"].get("additionalProperties") is False, f"{name} input not strict"
        assert bundle["output_schema"].get("additionalProperties") is False, f"{name} output not strict"


def test_secret_provider_uses_secret_manager_and_rejects_placeholders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify SecretProvider pulls from Secret Manager when enabled and never accepts placeholders."""
    assert is_placeholder_secret("your-gemini-api-key-placeholder") is True
    assert is_placeholder_secret("") is True
    assert is_placeholder_secret("synthetic-valid-token-987654321") is False

    # Local placeholder env is safely ignored
    monkeypatch.setenv("GOOGLE_API_KEY", "your-gemini-api-key-placeholder")
    local_provider = SecretProvider(Settings(use_secret_manager=False))
    assert local_provider.get_gemini_api_key(require_valid=False) is None
    with pytest.raises(RuntimeError):
        local_provider.get_gemini_api_key(require_valid=True)

    # Secret Manager path uses client cleanly
    @dataclass
    class _FakePayload:
        data: bytes

    @dataclass
    class _FakeResponse:
        payload: _FakePayload

    class _FakeSmClient:
        def __init__(self) -> None:
            self.requested_names: list[str] = []

        def access_secret_version(self, request: dict[str, str]) -> _FakeResponse:
            self.requested_names.append(request["name"])
            return _FakeResponse(payload=_FakePayload(data=b"sm-injected-synthetic-token-123"))

    fake_client = _FakeSmClient()
    sm_settings = Settings(
        use_secret_manager=True,
        gcp_project_id="my-synthetic-cloud-proj",
        gemini_api_key_secret_name="travel-rebooking-gemini-api-key",
    )
    sm_provider = SecretProvider(sm_settings, secret_manager_client=fake_client)
    resolved = sm_provider.get_gemini_api_key(require_valid=True)
    assert resolved == "sm-injected-synthetic-token-123"
    assert fake_client.requested_names == [
        "projects/my-synthetic-cloud-proj/secrets/travel-rebooking-gemini-api-key/versions/latest"
    ]


def test_env_example_contains_only_placeholders() -> None:
    """Ensure `.env.example` committed to Git contains zero real API keys."""
    env_example = Path(PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "GOOGLE_API_KEY=your-gemini-api-key-placeholder" in env_example
    assert "AIza" not in env_example
