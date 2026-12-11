"""Typed runtime configuration loaded strictly from environment variables."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


class Settings(BaseModel):
    """Application settings with safe local defaults and zero embedded secrets."""

    model_config = ConfigDict(extra="forbid")

    # Model provider and strategic routing
    use_vertexai: bool = Field(default=False)
    gcp_project_id: str = Field(default="")
    gcp_location: str = Field(default="us-central1")
    fast_model_name: str = Field(default="gemini-2.5-flash")
    planning_model_name: str = Field(default="gemini-2.5-pro")

    # Secret management
    use_secret_manager: bool = Field(default=False)
    gemini_api_key_secret_name: str = Field(default="travel-rebooking-gemini-api-key")

    # Persistent storage paths
    session_db_url: str = Field(default="sqlite+aiosqlite:///./data/sessions.db")
    memory_db_path: Path = Field(default_factory=lambda: PROJECT_ROOT / "data" / "travel_memory.db")
    synthetic_data_path: Path = Field(
        default_factory=lambda: PROJECT_ROOT / "data" / "synthetic_travel_data.json"
    )

    # Context & history compaction
    compaction_interval: int = Field(default=4, ge=1)
    compaction_overlap_size: int = Field(default=1, ge=0)
    compaction_max_tokens: int = Field(default=2400, ge=200)
    compaction_recent_turns: int = Field(default=4, ge=1)

    # Policy guardrails & HITL thresholds
    max_autonomous_budget_usd: float = Field(default=1000.0, gt=0.0)
    require_hitl_above_usd: float = Field(default=0.0, ge=0.0)

    # Observability & PII redaction
    log_level: str = Field(default="INFO")
    otel_service_name: str = Field(default="travel-rebooking-agent")
    otel_exporter_otlp_endpoint: str = Field(default="")
    use_cloud_dlp: bool = Field(default=False)

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> Settings:
        """Build Settings from environment variables (optionally reading a local .env)."""
        target_env = env_file or (PROJECT_ROOT / ".env")
        if target_env.exists():
            load_dotenv(dotenv_path=target_env, override=False)

        memory_db_raw = os.getenv("MEMORY_DB_PATH")
        synthetic_data_raw = os.getenv("SYNTHETIC_DATA_PATH")

        return cls(
            use_vertexai=_env_bool("GOOGLE_GENAI_USE_VERTEXAI", False),
            gcp_project_id=os.getenv("GCP_PROJECT_ID", ""),
            gcp_location=os.getenv("GCP_LOCATION", "us-central1"),
            fast_model_name=os.getenv("FAST_MODEL_NAME", "gemini-2.5-flash"),
            planning_model_name=os.getenv("PLANNING_MODEL_NAME", "gemini-2.5-pro"),
            use_secret_manager=_env_bool("USE_SECRET_MANAGER", False),
            gemini_api_key_secret_name=os.getenv(
                "GEMINI_API_KEY_SECRET_NAME", "travel-rebooking-gemini-api-key"
            ),
            session_db_url=os.getenv("SESSION_DB_URL", "sqlite+aiosqlite:///./data/sessions.db"),
            memory_db_path=Path(memory_db_raw)
            if memory_db_raw
            else PROJECT_ROOT / "data" / "travel_memory.db",
            synthetic_data_path=Path(synthetic_data_raw)
            if synthetic_data_raw
            else PROJECT_ROOT / "data" / "synthetic_travel_data.json",
            compaction_interval=int(os.getenv("COMPACTION_INTERVAL", "4")),
            compaction_overlap_size=int(os.getenv("COMPACTION_OVERLAP_SIZE", "1")),
            compaction_max_tokens=int(os.getenv("COMPACTION_MAX_TOKENS", "2400")),
            compaction_recent_turns=int(os.getenv("COMPACTION_RECENT_TURNS", "4")),
            max_autonomous_budget_usd=float(os.getenv("MAX_AUTONOMOUS_BUDGET_USD", "1000.0")),
            require_hitl_above_usd=float(os.getenv("REQUIRE_HITL_ABOVE_USD", "0.0")),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            otel_service_name=os.getenv("OTEL_SERVICE_NAME", "travel-rebooking-agent"),
            otel_exporter_otlp_endpoint=os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", ""),
            use_cloud_dlp=_env_bool("USE_CLOUD_DLP", False),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached process-wide settings."""
    return Settings.from_env()
