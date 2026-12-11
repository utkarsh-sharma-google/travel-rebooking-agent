"""Shared pytest fixtures providing isolated SQLite stores, OTel spans, and JSON log capture."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from travel_rebooking_agent.config.settings import PROJECT_ROOT, Settings
from travel_rebooking_agent.memory.persistent_store import TravelMemoryStore, reset_memory_store
from travel_rebooking_agent.observability.intent_outcome import get_intent_outcome_tracker
from travel_rebooking_agent.observability.logging_config import configure_logging
from travel_rebooking_agent.observability.tracing import configure_tracing


@pytest.fixture
def isolated_env(tmp_path: Path) -> dict[str, Any]:
    """Provide an isolated synthetic store, in-memory OTel span exporter, and JSON log stream."""
    db_path = tmp_path / "test_travel_memory.db"
    synthetic_path = PROJECT_ROOT / "data" / "synthetic_travel_data.json"

    log_stream = io.StringIO()
    configure_logging(log_level="DEBUG", stream=log_stream, force=True)
    span_exporter = configure_tracing(
        service_name="travel-rebooking-agent-test",
        enable_in_memory_exporter=True,
    )
    assert isinstance(span_exporter, InMemorySpanExporter)

    store = TravelMemoryStore(db_path=db_path, synthetic_data_path=synthetic_path)
    reset_memory_store(store)
    tracker = get_intent_outcome_tracker()
    tracker.clear()

    settings = Settings(
        memory_db_path=db_path,
        synthetic_data_path=synthetic_path,
        session_db_url=f"sqlite+aiosqlite:///{tmp_path / 'sessions.db'}",
    )

    def read_json_logs() -> list[dict[str, Any]]:
        lines = [line for line in log_stream.getvalue().splitlines() if line.strip()]
        return [json.loads(line) for line in lines]

    yield {
        "store": store,
        "settings": settings,
        "span_exporter": span_exporter,
        "tracker": tracker,
        "log_stream": log_stream,
        "read_json_logs": read_json_logs,
        "tmp_path": tmp_path,
    }

    reset_memory_store(None)
    tracker.clear()
