"""Asynchronous background memory consolidation so user turns are never UI-blocked."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any

from travel_rebooking_agent.memory.persistent_store import TravelMemoryStore
from travel_rebooking_agent.observability.logging_config import get_logger
from travel_rebooking_agent.observability.pii_redactor import PiiRedactor, get_pii_redactor
from travel_rebooking_agent.observability.tracing import start_span

_BUDGET_RE = re.compile(r"(?i)(?:under|below|max(?:imum)?|cap(?:\s+of)?)\s*\$(\d{2,5})")
_SEAT_RE = re.compile(r"(?i)\b(aisle|window)\s+seat")
_REDEYE_RE = re.compile(r"(?i)\b(?:no|avoid)\s+red-?eyes?\b")
_DIETARY_RE = re.compile(r"(?i)\b(vegetarian|vegan|gluten-free|halal|kosher)\b")


@dataclass(frozen=True)
class ConsolidationJob:
    """Queued background consolidation payload from a completed conversation turn."""

    traveler_id: str
    utterance: str
    session_id: str


class AsyncMemoryConsolidator:
    """Runs preference extraction & PII-scrubbed memory persistence in an async background task.

    Calling `enqueue_turn()` returns immediately (non-blocking) while the background worker
    extracts durable traveler preferences and writes redacted notes into `TravelMemoryStore`.
    """

    def __init__(
        self,
        *,
        store: TravelMemoryStore,
        redactor: PiiRedactor | None = None,
    ) -> None:
        self._store = store
        self._redactor = redactor or get_pii_redactor()
        self._logger = get_logger("memory.async_consolidator")
        self._queue: asyncio.Queue[ConsolidationJob | None] | None = None
        self._worker_task: asyncio.Task[None] | None = None
        self._processed_count: int = 0

    def _ensure_worker_started(self) -> asyncio.Queue[ConsolidationJob | None]:
        if self._queue is None:
            self._queue = asyncio.Queue()
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._worker_loop(), name="travel_memory_consolidator")
        return self._queue

    def enqueue_turn(self, *, traveler_id: str, utterance: str, session_id: str) -> None:
        """Schedule asynchronous memory consolidation without blocking the caller."""
        queue = self._ensure_worker_started()
        queue.put_nowait(
            ConsolidationJob(
                traveler_id=traveler_id,
                utterance=utterance,
                session_id=session_id,
            )
        )

    def _consolidate_sync(self, job: ConsolidationJob) -> dict[str, Any]:
        """Extract durable preferences and store PII-scrubbed notes in SQLite."""
        redacted = self._redactor.redact_text(job.utterance)
        text = redacted.text

        updates: dict[str, Any] = {}
        budget_match = _BUDGET_RE.search(text)
        if budget_match:
            updates["max_flight_budget_usd"] = float(budget_match.group(1))

        seat_match = _SEAT_RE.search(text)
        if seat_match:
            updates["seat_preference"] = seat_match.group(1).lower()

        if _REDEYE_RE.search(text):
            updates["avoid_redeye"] = True

        dietary_match = _DIETARY_RE.search(text)
        if dietary_match:
            updates["dietary_preference"] = dietary_match.group(1).lower()

        if updates:
            self._store.upsert_traveler_preferences(traveler_id=job.traveler_id, **updates)

        stored_note, pii_count = self._store.add_memory_note(
            traveler_id=job.traveler_id,
            category="preference_consolidation",
            note_text=text,
        )
        return {
            "traveler_id": job.traveler_id,
            "session_id": job.session_id,
            "extracted_updates": updates,
            "pii_redacted": redacted.redacted_count + pii_count,
            "stored_note": stored_note,
        }

    async def _worker_loop(self) -> None:
        assert self._queue is not None
        while True:
            job = await self._queue.get()
            if job is None:
                self._queue.task_done()
                break
            try:
                with start_span(
                    "memory.async_consolidate",
                    attributes={"traveler.id": job.traveler_id, "session.id": job.session_id},
                ):
                    # Offload blocking SQLite writes to a worker thread so the asyncio event loop stays responsive.
                    summary = await asyncio.to_thread(self._consolidate_sync, job)
                    self._processed_count += 1
                    self._logger.info("memory.consolidated_async", **summary)
            except Exception as exc:
                self._logger.error(
                    "memory.consolidation_failed",
                    traveler_id=job.traveler_id,
                    error=str(exc),
                )
            finally:
                self._queue.task_done()

    async def shutdown(self) -> None:
        """Flush pending jobs and stop the background consolidation worker cleanly."""
        if self._queue is not None and self._worker_task is not None and not self._worker_task.done():
            await self._queue.join()
            await self._queue.put(None)
            await self._worker_task

    @property
    def processed_count(self) -> int:
        """Number of background consolidation jobs completed."""
        return self._processed_count
