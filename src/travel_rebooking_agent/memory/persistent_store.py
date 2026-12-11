"""Persistent SQLite storage for synthetic travel records and semantic traveler memory."""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from travel_rebooking_agent.config.settings import Settings, get_settings
from travel_rebooking_agent.memory.db_helper import SqliteDatabaseHelper, TextSimilarityHelper
from travel_rebooking_agent.observability.logging_config import get_logger
from travel_rebooking_agent.observability.pii_redactor import PiiRedactor, get_pii_redactor


class TravelMemoryStore:
    """SQLite-backed persistent database for itineraries, preferences, and vector-searchable notes.

    Seeds strictly synthetic travel fixtures once on initialization and preserves updates
    (rebookings, late check-in requests, cancellations, and consolidated preference memories)
    across turns and restarts.
    """

    def __init__(
        self,
        *,
        db_path: Path,
        synthetic_data_path: Path,
        redactor: PiiRedactor | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.synthetic_data_path = Path(synthetic_data_path)
        self._db = SqliteDatabaseHelper(self.db_path)
        self._redactor = redactor or get_pii_redactor()
        self._logger = get_logger("memory.persistent_store")

        self._init_schema()
        self._seed_if_empty()

    def _init_schema(self) -> None:
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS metadata_kv (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS traveler_preferences (
                traveler_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                loyalty_tier TEXT NOT NULL,
                seat_preference TEXT NOT NULL,
                avoid_redeye INTEGER NOT NULL,
                max_flight_budget_usd REAL NOT NULL,
                dietary_preference TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS traveler_memories (
                memory_id TEXT PRIMARY KEY,
                traveler_id TEXT NOT NULL,
                category TEXT NOT NULL,
                note_text TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS flights (
                flight_id TEXT PRIMARY KEY,
                airline TEXT NOT NULL,
                origin_iata TEXT NOT NULL,
                destination_iata TEXT NOT NULL,
                travel_date TEXT NOT NULL,
                departure_time_local TEXT NOT NULL,
                arrival_time_local TEXT NOT NULL,
                cabin_class TEXT NOT NULL,
                price_usd REAL NOT NULL,
                seats_available INTEGER NOT NULL,
                is_redeye INTEGER NOT NULL,
                refundable INTEGER NOT NULL,
                status TEXT NOT NULL,
                disruption_reason TEXT,
                weather_waiver_active INTEGER NOT NULL,
                waiver_eligible_cabins_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS flight_bookings (
                booking_id TEXT PRIMARY KEY,
                traveler_id TEXT NOT NULL,
                flight_id TEXT NOT NULL,
                cabin_class TEXT NOT NULL,
                original_fare_usd REAL NOT NULL,
                status TEXT NOT NULL,
                confirmation_pnr TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS hotel_reservations (
                reservation_id TEXT PRIMARY KEY,
                traveler_id TEXT NOT NULL,
                hotel_name TEXT NOT NULL,
                city TEXT NOT NULL,
                checkin_date TEXT NOT NULL,
                nightly_rate_usd REAL NOT NULL,
                standard_checkin_cutoff_local TEXT NOT NULL,
                late_checkin_supported INTEGER NOT NULL,
                late_checkin_max_local TEXT NOT NULL,
                late_checkin_fee_usd REAL NOT NULL,
                cancellation_penalty_usd REAL NOT NULL,
                free_cancellation_deadline TEXT NOT NULL,
                status TEXT NOT NULL,
                late_checkin_requested_until TEXT,
                cancellation_reference TEXT,
                updated_at TEXT NOT NULL
            );
            """
        )

    def _seed_if_empty(self) -> None:
        row = self._db.fetch_one("SELECT COUNT(*) AS cnt FROM flights")
        if row and row["cnt"] > 0:
            return

        if not self.synthetic_data_path.exists():
            raise FileNotFoundError(f"Synthetic travel dataset not found at {self.synthetic_data_path}")

        payload = json.loads(self.synthetic_data_path.read_text(encoding="utf-8"))
        now = self._db.utc_now_iso()

        with self._db.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO metadata_kv(key, value_json) VALUES (?, ?)",
                ("nearby_airports", json.dumps(payload.get("nearby_airports", {}))),
            )
            conn.execute(
                "INSERT OR REPLACE INTO metadata_kv(key, value_json) VALUES (?, ?)",
                ("valid_airports", json.dumps(payload.get("valid_airports", []))),
            )

            for t in payload.get("travelers", []):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO traveler_preferences (
                        traveler_id, display_name, loyalty_tier, seat_preference,
                        avoid_redeye, max_flight_budget_usd, dietary_preference, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        t["traveler_id"],
                        t["display_name"],
                        t["loyalty_tier"],
                        t["seat_preference"],
                        int(bool(t["avoid_redeye"])),
                        float(t["max_flight_budget_usd"]),
                        t["dietary_preference"],
                        now,
                    ),
                )

            for f in payload.get("flights", []):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO flights (
                        flight_id, airline, origin_iata, destination_iata, travel_date,
                        departure_time_local, arrival_time_local, cabin_class, price_usd,
                        seats_available, is_redeye, refundable, status, disruption_reason,
                        weather_waiver_active, waiver_eligible_cabins_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f["flight_id"],
                        f["airline"],
                        f["origin_iata"],
                        f["destination_iata"],
                        f["travel_date"],
                        f["departure_time_local"],
                        f["arrival_time_local"],
                        f["cabin_class"],
                        float(f["price_usd"]),
                        int(f["seats_available"]),
                        int(bool(f["is_redeye"])),
                        int(bool(f["refundable"])),
                        f["status"],
                        f.get("disruption_reason"),
                        int(bool(f["weather_waiver_active"])),
                        json.dumps(f.get("waiver_eligible_cabins", [])),
                    ),
                )

            for b in payload.get("flight_bookings", []):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO flight_bookings (
                        booking_id, traveler_id, flight_id, cabin_class,
                        original_fare_usd, status, confirmation_pnr, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        b["booking_id"],
                        b["traveler_id"],
                        b["flight_id"],
                        b["cabin_class"],
                        float(b["original_fare_usd"]),
                        b["status"],
                        b["confirmation_pnr"],
                        now,
                    ),
                )

            for h in payload.get("hotel_reservations", []):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO hotel_reservations (
                        reservation_id, traveler_id, hotel_name, city, checkin_date,
                        nightly_rate_usd, standard_checkin_cutoff_local, late_checkin_supported,
                        late_checkin_max_local, late_checkin_fee_usd, cancellation_penalty_usd,
                        free_cancellation_deadline, status, late_checkin_requested_until,
                        cancellation_reference, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        h["reservation_id"],
                        h["traveler_id"],
                        h["hotel_name"],
                        h["city"],
                        h["checkin_date"],
                        float(h["nightly_rate_usd"]),
                        h["standard_checkin_cutoff_local"],
                        int(bool(h["late_checkin_supported"])),
                        h["late_checkin_max_local"],
                        float(h["late_checkin_fee_usd"]),
                        float(h["cancellation_penalty_usd"]),
                        h["free_cancellation_deadline"],
                        h["status"],
                        h.get("late_checkin_requested_until"),
                        None,
                        now,
                    ),
                )

        self._logger.info("memory.seeded_synthetic_store", db_path=str(self.db_path))

    # ------------------------------------------------------------------
    # Airport & Flight Queries
    # ------------------------------------------------------------------

    def get_valid_airports(self) -> set[str]:
        row = self._db.fetch_one("SELECT value_json FROM metadata_kv WHERE key = 'valid_airports'")
        return set(json.loads(row["value_json"])) if row else set()

    def get_nearby_airports(self, iata: str) -> list[str]:
        row = self._db.fetch_one("SELECT value_json FROM metadata_kv WHERE key = 'nearby_airports'")
        mapping = json.loads(row["value_json"]) if row else {}
        return list(mapping.get(iata.upper(), []))

    def _row_to_flight(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "flight_id": row["flight_id"],
            "airline": row["airline"],
            "origin_iata": row["origin_iata"],
            "destination_iata": row["destination_iata"],
            "travel_date": row["travel_date"],
            "departure_time_local": row["departure_time_local"],
            "arrival_time_local": row["arrival_time_local"],
            "cabin_class": row["cabin_class"],
            "price_usd": float(row["price_usd"]),
            "seats_available": int(row["seats_available"]),
            "is_redeye": bool(row["is_redeye"]),
            "refundable": bool(row["refundable"]),
            "status": row["status"],
            "disruption_reason": row["disruption_reason"],
            "weather_waiver_active": bool(row["weather_waiver_active"]),
            "waiver_eligible_cabins": json.loads(row["waiver_eligible_cabins_json"]),
        }

    def get_flight(self, flight_id: str) -> dict[str, Any] | None:
        row = self._db.fetch_one("SELECT * FROM flights WHERE UPPER(flight_id) = UPPER(?)", (flight_id,))
        return self._row_to_flight(row) if row else None

    def search_flights(
        self,
        *,
        origin_iata: str,
        destination_airports: list[str],
        travel_date: str,
        max_price_usd: float,
        avoid_redeye: bool,
    ) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in destination_airports)
        query = f"""
            SELECT * FROM flights
            WHERE origin_iata = ?
              AND destination_iata IN ({placeholders})
              AND travel_date = ?
              AND seats_available > 0
              AND status != 'canceled'
              AND price_usd <= ?
        """
        params: list[Any] = [origin_iata, *destination_airports, travel_date, max_price_usd]
        if avoid_redeye:
            query += " AND is_redeye = 0"
        query += " ORDER BY price_usd ASC, arrival_time_local ASC"

        rows = self._db.fetch_all(query, params)
        return [self._row_to_flight(r) for r in rows]

    # ------------------------------------------------------------------
    # Booking & Hotel Queries / Mutations
    # ------------------------------------------------------------------

    def get_flight_booking(self, booking_id: str) -> dict[str, Any] | None:
        row = self._db.fetch_one(
            "SELECT * FROM flight_bookings WHERE UPPER(booking_id) = UPPER(?)",
            (booking_id,),
        )
        return dict(row) if row else None

    def update_flight_booking(
        self,
        *,
        booking_id: str,
        new_flight_id: str,
        new_cabin_class: str,
        new_fare_usd: float,
    ) -> str:
        """Atomically update a flight booking and decrement seat inventory."""
        pnr = f"PNR-{uuid.uuid4().hex[:6].upper()}"
        now = self._db.utc_now_iso()
        with self._db.connect() as conn:
            conn.execute(
                """
                UPDATE flights
                SET seats_available = MAX(0, seats_available - 1)
                WHERE UPPER(flight_id) = UPPER(?)
                """,
                (new_flight_id,),
            )
            conn.execute(
                """
                UPDATE flight_bookings
                SET flight_id = ?, cabin_class = ?, original_fare_usd = ?,
                    status = 'rebooked', confirmation_pnr = ?, updated_at = ?
                WHERE UPPER(booking_id) = UPPER(?)
                """,
                (new_flight_id, new_cabin_class, new_fare_usd, pnr, now, booking_id),
            )
        return pnr

    def get_hotel_reservation(self, reservation_id: str) -> dict[str, Any] | None:
        row = self._db.fetch_one(
            "SELECT * FROM hotel_reservations WHERE UPPER(reservation_id) = UPPER(?)",
            (reservation_id,),
        )
        if not row:
            return None
        result = dict(row)
        result["late_checkin_supported"] = bool(result["late_checkin_supported"])
        return result

    def set_hotel_late_checkin(self, *, reservation_id: str, arrival_local: str) -> None:
        self._db.execute(
            """
            UPDATE hotel_reservations
            SET late_checkin_requested_until = ?, updated_at = ?
            WHERE UPPER(reservation_id) = UPPER(?)
            """,
            (arrival_local, self._db.utc_now_iso(), reservation_id),
        )

    def cancel_hotel_reservation(self, *, reservation_id: str) -> str:
        ref = f"CXL-{uuid.uuid4().hex[:6].upper()}"
        self._db.execute(
            """
            UPDATE hotel_reservations
            SET status = 'canceled', cancellation_reference = ?, updated_at = ?
            WHERE UPPER(reservation_id) = UPPER(?)
            """,
            (ref, self._db.utc_now_iso(), reservation_id),
        )
        return ref

    # ------------------------------------------------------------------
    # Persistent Traveler Preferences & Vector-Searchable Memory Notes
    # ------------------------------------------------------------------

    def get_traveler_preferences(self, traveler_id: str) -> dict[str, Any] | None:
        row = self._db.fetch_one(
            "SELECT * FROM traveler_preferences WHERE traveler_id = ?",
            (traveler_id,),
        )
        if not row:
            return None
        data = dict(row)
        data["avoid_redeye"] = bool(data["avoid_redeye"])
        return data

    def upsert_traveler_preferences(
        self,
        *,
        traveler_id: str,
        seat_preference: str | None = None,
        avoid_redeye: bool | None = None,
        max_flight_budget_usd: float | None = None,
        dietary_preference: str | None = None,
        loyalty_tier: str | None = None,
    ) -> dict[str, Any]:
        """Update structured persistent traveler preferences safely across sessions."""
        existing = self.get_traveler_preferences(traveler_id) or {
            "traveler_id": traveler_id,
            "display_name": "Synthetic Traveler",
            "loyalty_tier": "Standard",
            "seat_preference": "any",
            "avoid_redeye": False,
            "max_flight_budget_usd": 600.0,
            "dietary_preference": "none",
        }
        updated = {
            "traveler_id": traveler_id,
            "display_name": existing["display_name"],
            "loyalty_tier": loyalty_tier or existing["loyalty_tier"],
            "seat_preference": seat_preference or existing["seat_preference"],
            "avoid_redeye": (
                bool(avoid_redeye) if avoid_redeye is not None else bool(existing["avoid_redeye"])
            ),
            "max_flight_budget_usd": (
                float(max_flight_budget_usd)
                if max_flight_budget_usd is not None
                else float(existing["max_flight_budget_usd"])
            ),
            "dietary_preference": dietary_preference or existing["dietary_preference"],
        }
        self._db.execute(
            """
            INSERT OR REPLACE INTO traveler_preferences (
                traveler_id, display_name, loyalty_tier, seat_preference,
                avoid_redeye, max_flight_budget_usd, dietary_preference, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                updated["traveler_id"],
                updated["display_name"],
                updated["loyalty_tier"],
                updated["seat_preference"],
                int(updated["avoid_redeye"]),
                updated["max_flight_budget_usd"],
                updated["dietary_preference"],
                self._db.utc_now_iso(),
            ),
        )
        return updated

    def add_memory_note(self, *, traveler_id: str, category: str, note_text: str) -> tuple[str, int]:
        """Scrub PII from a memory note and persist it to SQLite.

        Returns:
            Tuple of `(redacted_text, pii_items_redacted)`.
        """
        redacted = self._redactor.redact_text(note_text)
        memory_id = f"mem-{uuid.uuid4().hex[:10]}"
        self._db.execute(
            """
            INSERT INTO traveler_memories (memory_id, traveler_id, category, note_text, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (memory_id, traveler_id, category, redacted.text, self._db.utc_now_iso()),
        )
        return redacted.text, redacted.redacted_count

    def search_memory_notes(self, *, traveler_id: str, query: str | None = None, limit: int = 5) -> list[str]:
        """Retrieve relevant persisted memory notes using lexical cosine similarity."""
        rows = self._db.fetch_all(
            """
            SELECT category, note_text, created_at
            FROM traveler_memories
            WHERE traveler_id = ?
            ORDER BY created_at DESC
            """,
            (traveler_id,),
        )
        if not rows:
            return []

        if not query:
            return [f"[{r['category']}] {r['note_text']}" for r in rows[:limit]]

        docs = [(f"{r['category']} {r['note_text']}", f"[{r['category']}] {r['note_text']}") for r in rows]
        return TextSimilarityHelper.rank_documents(query=query, documents=docs, limit=limit)


_STORE_INSTANCE: TravelMemoryStore | None = None


def get_memory_store(settings: Settings | None = None) -> TravelMemoryStore:
    """Return the active persistent TravelMemoryStore singleton."""
    global _STORE_INSTANCE
    if _STORE_INSTANCE is None:
        cfg = settings or get_settings()
        _STORE_INSTANCE = TravelMemoryStore(
            db_path=cfg.memory_db_path,
            synthetic_data_path=cfg.synthetic_data_path,
        )
    return _STORE_INSTANCE


def reset_memory_store(store: TravelMemoryStore | None = None) -> None:
    """Replace or clear the global store reference (used for isolated test fixtures)."""
    global _STORE_INSTANCE
    _STORE_INSTANCE = store
