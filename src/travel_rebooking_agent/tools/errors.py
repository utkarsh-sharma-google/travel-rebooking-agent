"""Guided error-handling helpers that return actionable recovery instructions to the LLM."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from travel_rebooking_agent.models.schemas import ToolErrorResponse


def build_guided_error(
    *,
    error_code: str,
    message: str,
    recovery_instructions: str,
    suggested_next_tool: str | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct a schema-validated `ToolErrorResponse` dict with recovery guidance."""
    payload = ToolErrorResponse(
        error_code=error_code,
        message=message,
        recovery_instructions=recovery_instructions,
        suggested_next_tool=suggested_next_tool,
        details=details or {},
    )
    return payload.model_dump(mode="json")


def build_validation_error(
    *,
    tool_name: str,
    exc: ValidationError,
    recovery_instructions: str,
    suggested_next_tool: str | None = None,
) -> dict[str, Any]:
    """Convert a Pydantic ValidationError into a guided recovery payload instead of crashing."""
    error_messages = [
        f"{'.'.join(str(p) for p in err.get('loc', ()))}: {err.get('msg', 'invalid value')}"
        for err in exc.errors()
    ]
    return build_guided_error(
        error_code="INVALID_TOOL_ARGUMENTS",
        message=f"Invalid input arguments for `{tool_name}`: {'; '.join(error_messages)}",
        recovery_instructions=recovery_instructions,
        suggested_next_tool=suggested_next_tool or tool_name,
        details={"validation_errors": error_messages},
    )
