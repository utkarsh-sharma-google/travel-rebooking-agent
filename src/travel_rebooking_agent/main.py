"""Command-line entrypoint for Travel Rebooking Agent setup checks and interactive runs."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from travel_rebooking_agent.agents.app import create_runner
from travel_rebooking_agent.agents.model_router import ModelRouter
from travel_rebooking_agent.agents.session_helper import SessionInteractionHelper
from travel_rebooking_agent.config.secrets import SecretProvider
from travel_rebooking_agent.config.settings import get_settings
from travel_rebooking_agent.memory.async_consolidator import AsyncMemoryConsolidator
from travel_rebooking_agent.memory.compaction import HistoryCompactor
from travel_rebooking_agent.memory.persistent_store import get_memory_store
from travel_rebooking_agent.models.schemas import export_tool_json_schemas
from travel_rebooking_agent.observability.logging_config import configure_logging, get_logger


async def _run_interactive_session(traveler_id: str) -> int:
    """Run an interactive multi-turn ADK session via `SessionInteractionHelper`."""
    settings = get_settings()
    logger = get_logger("cli.session")

    secrets = SecretProvider(settings)
    if not secrets.configure_genai_environment():
        logger.error(
            "cli.missing_credentials",
            message=(
                "Valid credentials not configured. Copy .env.example to .env and replace "
                "placeholder values or enable Vertex AI / Secret Manager."
            ),
        )
        return 1

    session_helper = SessionInteractionHelper(
        runner=create_runner(settings),
        consolidator=AsyncMemoryConsolidator(store=get_memory_store(settings)),
        compactor=HistoryCompactor(
            max_tokens=settings.compaction_max_tokens,
            recent_turns_to_keep=settings.compaction_recent_turns,
        ),
    )
    session_id = await session_helper.start_session(traveler_id=traveler_id)
    logger.info("cli.session_started", traveler_id=traveler_id, session_id=session_id)

    try:
        while True:
            try:
                user_text = input(f"\n[{traveler_id}] > ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not user_text or user_text.lower() in {"exit", "quit"}:
                break

            responses = await session_helper.run_turn(
                traveler_id=traveler_id,
                session_id=session_id,
                user_text=user_text,
            )
            for chunk in responses:
                sys.stdout.write(f"\n[assistant] {chunk}\n")
                sys.stdout.flush()
    finally:
        consolidated_turns = await session_helper.shutdown()
        logger.info(
            "cli.session_closed",
            session_id=session_id,
            consolidated_turns=consolidated_turns,
        )
    return 0


def cli(argv: list[str] | None = None) -> int:
    """CLI entrypoint for inspecting schemas, validating configuration, or running chat."""
    parser = argparse.ArgumentParser(
        prog="travel-rebooking-agent",
        description="Travel Rebooking Agent — Google ADK multi-agent travel recovery system.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("verify-config", help="Validate local settings, model routing, and fixtures.")
    sub.add_parser("export-schemas", help="Export strict Pydantic JSON schemas for all tools.")

    run_parser = sub.add_parser("chat", help="Start an interactive ADK session (requires API key).")
    run_parser.add_argument("--traveler-id", default="traveler_001")

    args = parser.parse_args(argv)
    settings = get_settings()
    configure_logging(log_level=settings.log_level)

    if args.command == "verify-config":
        secrets = SecretProvider(settings)
        store = get_memory_store(settings)
        router = ModelRouter(settings)
        report = {
            "service": settings.otel_service_name,
            "credentials_ready": secrets.configure_genai_environment(),
            "use_vertexai": settings.use_vertexai,
            "use_secret_manager": settings.use_secret_manager,
            "model_routing": router.routing_table(),
            "supported_airports": sorted(store.get_valid_airports()),
            "memory_db_path": str(settings.memory_db_path),
        }
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
        return 0

    if args.command == "export-schemas":
        sys.stdout.write(json.dumps(export_tool_json_schemas(), indent=2) + "\n")
        return 0

    if args.command == "chat":
        return asyncio.run(_run_interactive_session(traveler_id=args.traveler_id))

    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
