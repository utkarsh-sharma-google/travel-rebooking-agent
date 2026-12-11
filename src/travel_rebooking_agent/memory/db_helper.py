"""Reusable SQLite connection and offline lexical similarity helper classes."""

from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_WORD_RE = re.compile(r"[a-z0-9]+")


class SqliteDatabaseHelper:
    """Thin reusable wrapper around SQLite reducing repetitive connection and row boilerplate."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def utc_now_iso() -> str:
        """Return an ISO-8601 UTC timestamp string for audit columns."""
        return datetime.now(UTC).isoformat()

    def connect(self) -> sqlite3.Connection:
        """Open a SQLite connection configured with dictionary-style `sqlite3.Row` access."""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def executescript(self, sql_script: str) -> None:
        """Execute a multi-statement DDL/schema initialization script atomically."""
        with self.connect() as conn:
            conn.executescript(sql_script)

    def execute(self, sql: str, params: Sequence[Any] = ()) -> None:
        """Execute a single parameterized write statement inside a committed transaction."""
        with self.connect() as conn:
            conn.execute(sql, params)

    def fetch_one(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        """Execute a parameterized query and return a single row or None."""
        with self.connect() as conn:
            return conn.execute(sql, params).fetchone()

    def fetch_all(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        """Execute a parameterized query and return all matching rows."""
        with self.connect() as conn:
            return conn.execute(sql, params).fetchall()


class TextSimilarityHelper:
    """Lightweight offline bag-of-words cosine similarity helper for memory note retrieval."""

    @staticmethod
    def tokenize(text: str) -> list[str]:
        """Extract lowercase alphanumeric tokens for deterministic similarity scoring."""
        return _WORD_RE.findall(text.lower())

    @staticmethod
    def cosine_similarity(vec_a: Counter[str], vec_b: Counter[str]) -> float:
        """Compute cosine similarity in [0.0, 1.0] between two token-frequency vectors."""
        if not vec_a or not vec_b:
            return 0.0
        common = set(vec_a) & set(vec_b)
        dot = sum(vec_a[token] * vec_b[token] for token in common)
        norm_a = math.sqrt(sum(val * val for val in vec_a.values()))
        norm_b = math.sqrt(sum(val * val for val in vec_b.values()))
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        return dot / (norm_a * norm_b)

    @classmethod
    def rank_documents(
        cls,
        *,
        query: str,
        documents: Iterable[tuple[str, str]],
        limit: int = 5,
    ) -> list[str]:
        """Rank `(searchable_text, display_text)` pairs by relevance to `query`.

        Falls back to preserving recency order if no document shares tokens with `query`.
        """
        query_vec = Counter(cls.tokenize(query))
        scored: list[tuple[float, str]] = [
            (cls.cosine_similarity(query_vec, Counter(cls.tokenize(searchable))), display)
            for searchable, display in documents
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        positive_matches = [display for score, display in scored[:limit] if score > 0.0]
        return positive_matches or [display for _, display in scored[:limit]]
