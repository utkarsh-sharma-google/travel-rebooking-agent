"""Strategic model routing assigning fast vs. deep-reasoning Gemini models by task tier."""

from __future__ import annotations

from enum import StrEnum

from travel_rebooking_agent.config.settings import Settings, get_settings
from travel_rebooking_agent.observability.logging_config import get_logger


class TaskComplexityTier(StrEnum):
    """Operational complexity tiers used to select optimal Gemini models."""

    ROUTING_COORDINATION = "routing_coordination"
    PARALLEL_LOOKUP = "parallel_lookup"
    COMPLEX_PLANNING = "complex_planning"
    SELF_EVAL = "self_eval"
    EXECUTION = "execution"


class ModelRouter:
    """Routes each sub-agent or task tier to the optimal Gemini model for cost and quality.

    - Fast lookup, routing, self-evaluation, and deterministic tool execution -> `gemini-2.5-flash`
    - Multi-constraint itinerary optimization and disruption trade-off planning -> `gemini-2.5-pro`
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._logger = get_logger("agents.model_router")
        self._tier_map: dict[TaskComplexityTier, str] = {
            TaskComplexityTier.ROUTING_COORDINATION: self._settings.fast_model_name,
            TaskComplexityTier.PARALLEL_LOOKUP: self._settings.fast_model_name,
            TaskComplexityTier.COMPLEX_PLANNING: self._settings.planning_model_name,
            TaskComplexityTier.SELF_EVAL: self._settings.fast_model_name,
            TaskComplexityTier.EXECUTION: self._settings.fast_model_name,
        }

    def select_model(self, tier: TaskComplexityTier, *, agent_name: str = "") -> str:
        """Resolve the Gemini model identifier for a given task complexity tier."""
        model_name = self._tier_map[tier]
        self._logger.debug(
            "model_router.selected",
            tier=tier.value,
            agent_name=agent_name,
            model=model_name,
        )
        return model_name

    def routing_table(self) -> dict[str, str]:
        """Return a serializable snapshot of the active task-to-model routing table."""
        return {tier.value: model for tier, model in self._tier_map.items()}
