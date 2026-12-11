"""Multi-agent ADK orchestration using Coordinator, Sequential, and Parallel patterns."""

from __future__ import annotations

from google.adk.agents import LlmAgent, ParallelAgent, SequentialAgent

from travel_rebooking_agent.agents.model_router import ModelRouter, TaskComplexityTier
from travel_rebooking_agent.config.settings import Settings, get_settings
from travel_rebooking_agent.models.schemas import PolicySelfEvalOutput
from travel_rebooking_agent.prompts.constitution import (
    BOOKING_EXECUTION_CONSTITUTION,
    COORDINATOR_CONSTITUTION,
    FLIGHT_OPTIONS_CONSTITUTION,
    ITINERARY_OPTIMIZER_CONSTITUTION,
    LODGING_POLICY_CONSTITUTION,
    POLICY_SELF_EVAL_CONSTITUTION,
)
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


def build_agent_hierarchy(settings: Settings | None = None) -> LlmAgent:
    """Construct the Travel Rebooking Agent multi-agent ADK graph.

    Architecture:
        travel_rebooking_coordinator (LlmAgent - Flash)
        ├── recovery_planning_pipeline (SequentialAgent)
        │   ├── disruption_research_parallel (ParallelAgent)
        │   │   ├── flight_options_agent (LlmAgent - Flash)
        │   │   └── lodging_policy_agent (LlmAgent - Flash)
        │   ├── itinerary_optimizer_agent (LlmAgent - Pro)
        │   └── policy_self_eval_agent (LlmAgent - Flash)
        └── booking_execution_agent (LlmAgent - Flash, HITL-gated tools)
    """
    cfg = settings or get_settings()
    router = ModelRouter(cfg)

    flight_options_agent = LlmAgent(
        name="flight_options_agent",
        model=router.select_model(TaskComplexityTier.PARALLEL_LOOKUP, agent_name="flight_options_agent"),
        description="Checks flight disruption status, weather waivers, and candidate replacement flights.",
        instruction=FLIGHT_OPTIONS_CONSTITUTION,
        tools=[
            fetch_flight_disruption_status,
            search_available_flights,
            calculate_rebooking_cost_delta,
            lookup_traveler_preferences,
        ],
        output_key="flight_research_findings",
    )

    lodging_policy_agent = LlmAgent(
        name="lodging_policy_agent",
        model=router.select_model(TaskComplexityTier.PARALLEL_LOOKUP, agent_name="lodging_policy_agent"),
        description="Inspects hotel check-in cutoffs, cancellation penalties, and complimentary late check-in rules.",
        instruction=LODGING_POLICY_CONSTITUTION,
        tools=[check_hotel_cancellation_policy],
        output_key="lodging_policy_findings",
    )

    disruption_research_parallel = ParallelAgent(
        name="disruption_research_parallel",
        description="Runs flight disruption/option lookup and hotel policy checks concurrently.",
        sub_agents=[flight_options_agent, lodging_policy_agent],
    )

    # Pro model handles multi-constraint trade-offs (waivers, fare deltas, hotel cutoffs).
    itinerary_optimizer_agent = LlmAgent(
        name="itinerary_optimizer_agent",
        model=router.select_model(
            TaskComplexityTier.COMPLEX_PLANNING, agent_name="itinerary_optimizer_agent"
        ),
        description=(
            "Performs multi-constraint reasoning across flight waivers, fare deltas, hotel "
            "cutoffs, and traveler preferences to recommend ranked recovery options."
        ),
        instruction=ITINERARY_OPTIMIZER_CONSTITUTION,
        tools=[calculate_rebooking_cost_delta, lookup_traveler_preferences],
        output_key="ranked_recovery_plan",
    )

    policy_self_eval_agent = LlmAgent(
        name="policy_self_eval_agent",
        model=router.select_model(TaskComplexityTier.SELF_EVAL, agent_name="policy_self_eval_agent"),
        description="Self-evaluates draft recovery plans against budget, transparency, and PII policies.",
        instruction=POLICY_SELF_EVAL_CONSTITUTION,
        output_schema=PolicySelfEvalOutput,
        output_key="verified_recovery_plan",
    )

    recovery_planning_pipeline = SequentialAgent(
        name="recovery_planning_pipeline",
        description=(
            "Sequential workflow: parallel flight/hotel research -> Pro itinerary optimization -> "
            "policy self-evaluation critic."
        ),
        sub_agents=[
            disruption_research_parallel,
            itinerary_optimizer_agent,
            policy_self_eval_agent,
        ],
    )

    # Isolated from planning agents so mutations occur only after option review.
    booking_execution_agent = LlmAgent(
        name="booking_execution_agent",
        model=router.select_model(TaskComplexityTier.EXECUTION, agent_name="booking_execution_agent"),
        description=(
            "Executes hotel late check-in protection and HITL-gated flight rebookings or hotel cancellations."
        ),
        instruction=BOOKING_EXECUTION_CONSTITUTION,
        tools=[
            request_hotel_late_checkin,
            commit_flight_rebooking,
            cancel_hotel_reservation_with_penalty,
            save_traveler_preference_note,
        ],
    )

    coordinator = LlmAgent(
        name="travel_rebooking_coordinator",
        model=router.select_model(
            TaskComplexityTier.ROUTING_COORDINATION, agent_name="travel_rebooking_coordinator"
        ),
        description=(
            "Root coordinator routing travel planning, disruption recovery, and HITL-gated "
            "rebooking execution."
        ),
        instruction=COORDINATOR_CONSTITUTION,
        tools=[lookup_traveler_preferences, save_traveler_preference_note],
        sub_agents=[recovery_planning_pipeline, booking_execution_agent],
    )
    return coordinator
