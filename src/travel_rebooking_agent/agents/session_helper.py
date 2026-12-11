"""Reusable ADK session and turn-execution helper separating runner plumbing from CLI I/O."""

from __future__ import annotations

import uuid
from typing import Any

from google.genai import types

from travel_rebooking_agent.memory.async_consolidator import AsyncMemoryConsolidator
from travel_rebooking_agent.memory.compaction import (
    CompactedHistory,
    ConversationMessage,
    HistoryCompactor,
)
from travel_rebooking_agent.observability.tracing import start_span


class SessionInteractionHelper:
    """Encapsulates ADK session creation, traced turns, history compaction, and async memory.

    Decouples ADK `Runner` event streaming, local `HistoryCompactor` budgeting, and OpenTelemetry
    span management from terminal I/O so the same session logic can be reused by CLI, web APIs,
    or automated tests.
    """

    def __init__(
        self,
        *,
        runner: Any,
        consolidator: AsyncMemoryConsolidator | None = None,
        compactor: HistoryCompactor | None = None,
    ) -> None:
        self._runner = runner
        self._consolidator = consolidator
        self._compactor = compactor or HistoryCompactor()
        self._history: list[ConversationMessage] = []

    @staticmethod
    def generate_session_id() -> str:
        """Generate a short, readable session identifier for tracing and persistence."""
        return f"sess-{uuid.uuid4().hex[:8]}"

    @staticmethod
    def build_user_content(text: str) -> types.Content:
        """Wrap plain user text into a Google GenAI `Content` message."""
        return types.Content(role="user", parts=[types.Part.from_text(text=text)])

    @staticmethod
    def extract_text_parts(event: Any) -> list[str]:
        """Extract all non-empty text chunks from an ADK runner event safely."""
        content = getattr(event, "content", None)
        parts = getattr(content, "parts", None) if content is not None else None
        if not parts:
            return []
        return [text for part in parts if (text := getattr(part, "text", None))]

    async def start_session(self, *, traveler_id: str, session_id: str | None = None) -> str:
        """Create a persistent ADK session for `traveler_id` and return its `session_id`."""
        resolved_id = session_id or self.generate_session_id()
        await self._runner.session_service.create_session(
            app_name=self._runner.app_name,
            user_id=traveler_id,
            session_id=resolved_id,
        )
        return resolved_id

    def get_compacted_history(self) -> CompactedHistory:
        """Return the current session history compacted within configured token/turn bounds."""
        return self._compactor.compact(self._history)

    async def run_turn(
        self,
        *,
        traveler_id: str,
        session_id: str,
        user_text: str,
    ) -> list[str]:
        """Execute one traced ADK turn, update compacted history, and enqueue async memory."""
        responses: list[str] = []
        self._history.append(ConversationMessage(role="user", content=user_text))

        with start_span(
            "travel_rebooking.handle_request",
            attributes={"traveler.id": traveler_id, "session.id": session_id},
        ):
            content = self.build_user_content(user_text)
            async for event in self._runner.run_async(
                user_id=traveler_id,
                session_id=session_id,
                new_message=content,
            ):
                responses.extend(self.extract_text_parts(event))

            if responses:
                self._history.append(
                    ConversationMessage(role="assistant", content="\n".join(responses))
                )
            self.get_compacted_history()

            if self._consolidator is not None:
                self._consolidator.enqueue_turn(
                    traveler_id=traveler_id,
                    utterance=user_text,
                    session_id=session_id,
                )
        return responses

    async def shutdown(self) -> int:
        """Flush and stop the background memory consolidator, returning processed job count."""
        if self._consolidator is None:
            return 0
        await self._consolidator.shutdown()
        return self._consolidator.processed_count
