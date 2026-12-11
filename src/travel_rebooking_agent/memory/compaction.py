"""Token-aware conversation history compaction with pinned-fact preservation."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from travel_rebooking_agent.observability.logging_config import get_logger
from travel_rebooking_agent.observability.pii_redactor import PiiRedactor, get_pii_redactor

# Domain tokens that must never be dropped when summarizing long conversations
# (e.g., active booking references, disrupted flight numbers, and traveler limits).
_PIN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("flight_booking", re.compile(r"\bFLT-\d{4}\b")),
    ("hotel_reservation", re.compile(r"\bHTL-\d{4}\b")),
    ("flight_id", re.compile(r"\bTP-\d{3,4}\b")),
    ("budget_cap", re.compile(r"\$\d{2,5}(?:\.\d{2})?")),
    ("seat_preference", re.compile(r"(?i)\b(aisle|window)\s+seat\b")),
    ("redeye_constraint", re.compile(r"(?i)\bno\s+red-?eyes?\b")),
]


@dataclass(frozen=True)
class ConversationMessage:
    """Single message turn inside a travel concierge session."""

    role: str
    content: str


@dataclass(frozen=True)
class CompactedHistory:
    """Result of compacting a conversation history to stay inside a token budget."""

    summary: str
    pinned_facts: dict[str, list[str]]
    retained_messages: list[ConversationMessage]
    original_turn_count: int
    compacted_turn_count: int
    original_estimated_tokens: int
    compacted_estimated_tokens: int
    was_compacted: bool = field(default=False)


class HistoryCompactor:
    """Manages context bloat via sliding windows, pinned-fact extraction, and summarization.

    Complements Google ADK's built-in `EventsCompactionConfig` with deterministic local
    token-budget compaction so long multi-option itineraries never overflow context limits
    or lose critical identifiers (`FLT-*`, `HTL-*`, budget caps).
    """

    def __init__(
        self,
        *,
        max_tokens: int = 2400,
        recent_turns_to_keep: int = 4,
        redactor: PiiRedactor | None = None,
    ) -> None:
        self._max_tokens = max_tokens
        self._recent_turns_to_keep = recent_turns_to_keep
        self._redactor = redactor or get_pii_redactor()
        self._logger = get_logger("memory.compaction")

    @staticmethod
    def estimate_tokens(text: str) -> int:
        """Conservative token approximation (~4 chars/token) for fast local budgeting."""
        if not text:
            return 0
        return max(1, (len(text) + 3) // 4)

    def _estimate_messages_tokens(self, messages: list[ConversationMessage]) -> int:
        return sum(self.estimate_tokens(f"{m.role}: {m.content}") for m in messages)

    def extract_pinned_facts(self, messages: list[ConversationMessage]) -> dict[str, list[str]]:
        """Extract critical domain tokens that must survive summarization."""
        pinned: dict[str, list[str]] = {}
        for msg in messages:
            safe_text = self._redactor.redact_text(msg.content).text
            for label, pattern in _PIN_PATTERNS:
                for match in pattern.findall(safe_text):
                    token = match if isinstance(match, str) else " ".join(match)
                    bucket = pinned.setdefault(label, [])
                    if token not in bucket:
                        bucket.append(token)
        return pinned

    def compact(self, messages: list[ConversationMessage]) -> CompactedHistory:
        """Compact older conversation turns whenever token budget or turn window is exceeded."""
        original_tokens = self._estimate_messages_tokens(messages)
        pinned = self.extract_pinned_facts(messages)

        if len(messages) <= self._recent_turns_to_keep and original_tokens <= self._max_tokens:
            return CompactedHistory(
                summary="",
                pinned_facts=pinned,
                retained_messages=list(messages),
                original_turn_count=len(messages),
                compacted_turn_count=len(messages),
                original_estimated_tokens=original_tokens,
                compacted_estimated_tokens=original_tokens,
                was_compacted=False,
            )

        keep_count = min(self._recent_turns_to_keep, len(messages))
        older_turns = messages[:-keep_count] if keep_count > 0 else messages
        recent_turns = messages[-keep_count:] if keep_count > 0 else []

        summary_lines = [
            f"Compacted {len(older_turns)} earlier turns.",
        ]
        if pinned:
            fact_chunks = [f"{k}={','.join(v)}" for k, v in sorted(pinned.items())]
            summary_lines.append("Pinned itinerary facts: " + "; ".join(fact_chunks))

        for turn in older_turns[-4:]:
            scrubbed = self._redactor.redact_text(turn.content).text.replace("\n", " ")
            snippet = scrubbed[:90] + ("..." if len(scrubbed) > 90 else "")
            summary_lines.append(f"- {turn.role}: {snippet}")

        summary = "\n".join(summary_lines)
        retained = [
            ConversationMessage(role=m.role, content=self._redactor.redact_text(m.content).text)
            for m in recent_turns
        ]

        while retained and (
            self.estimate_tokens(summary) + self._estimate_messages_tokens(retained) > self._max_tokens
            and len(retained) > 1
        ):
            retained.pop(0)

        compacted_tokens = self.estimate_tokens(summary) + self._estimate_messages_tokens(retained)
        self._logger.info(
            "memory.history_compacted",
            original_turns=len(messages),
            retained_turns=len(retained),
            original_tokens=original_tokens,
            compacted_tokens=compacted_tokens,
            pinned_categories=sorted(pinned.keys()),
        )
        return CompactedHistory(
            summary=summary,
            pinned_facts=pinned,
            retained_messages=retained,
            original_turn_count=len(messages),
            compacted_turn_count=len(retained),
            original_estimated_tokens=original_tokens,
            compacted_estimated_tokens=compacted_tokens,
            was_compacted=True,
        )
