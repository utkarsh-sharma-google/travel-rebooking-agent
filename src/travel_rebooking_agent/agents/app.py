"""ADK App factory wiring compaction, resumability, persistent sessions, and global plugins."""

from __future__ import annotations

from google.adk.apps import App, ResumabilityConfig
from google.adk.apps.app import EventsCompactionConfig
from google.adk.runners import Runner
from google.adk.sessions import DatabaseSessionService

from travel_rebooking_agent.agents.orchestrator import build_agent_hierarchy
from travel_rebooking_agent.config.secrets import SecretProvider
from travel_rebooking_agent.config.settings import Settings, get_settings
from travel_rebooking_agent.guardrails.policy_plugin import PolicyGuardrailPlugin
from travel_rebooking_agent.memory.persistent_store import get_memory_store
from travel_rebooking_agent.observability.intent_outcome import ObservabilityPlugin
from travel_rebooking_agent.observability.logging_config import configure_logging
from travel_rebooking_agent.observability.pii_redactor import PiiRedactor
from travel_rebooking_agent.observability.tracing import configure_tracing


def build_adk_app(settings: Settings | None = None) -> App:
    """Create the production-configured Google ADK App container.

    Wires together:
    - Multi-agent hierarchy (`Coordinator` -> `SequentialAgent` + `ParallelAgent` + Executor)
    - Native `EventsCompactionConfig` for automatic history compaction
    - `ResumabilityConfig(is_resumable=True)` enabling HITL tool pause/resume
    - Global `PolicyGuardrailPlugin` and `ObservabilityPlugin`
    """
    cfg = settings or get_settings()
    redactor = PiiRedactor(
        use_cloud_dlp=cfg.use_cloud_dlp,
        gcp_project_id=cfg.gcp_project_id,
    )
    configure_logging(log_level=cfg.log_level, redactor=redactor)
    configure_tracing(
        service_name=cfg.otel_service_name,
        otlp_endpoint=cfg.otel_exporter_otlp_endpoint,
    )
    SecretProvider(cfg).configure_genai_environment()
    get_memory_store(cfg)

    root_agent = build_agent_hierarchy(cfg)
    plugins = [
        PolicyGuardrailPlugin(
            max_autonomous_budget_usd=cfg.max_autonomous_budget_usd,
            redactor=redactor,
        ),
        ObservabilityPlugin(redactor=redactor),
    ]

    return App(
        name="travel_rebooking_agent",
        root_agent=root_agent,
        events_compaction_config=EventsCompactionConfig(
            compaction_interval=cfg.compaction_interval,
            overlap_size=cfg.compaction_overlap_size,
        ),
        resumability_config=ResumabilityConfig(is_resumable=True),
        plugins=plugins,
    )


def create_session_service(settings: Settings | None = None) -> DatabaseSessionService:
    """Create a persistent ADK DatabaseSessionService backed by SQLite or Cloud SQL."""
    cfg = settings or get_settings()
    return DatabaseSessionService(db_url=cfg.session_db_url)


def create_runner(settings: Settings | None = None) -> Runner:
    """Create a persistent ADK Runner bound to the configured App and DatabaseSessionService."""
    cfg = settings or get_settings()
    app = build_adk_app(cfg)
    session_service = create_session_service(cfg)
    return Runner(app=app, session_service=session_service)
