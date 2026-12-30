"""SQLite persistence for calendar slots and booked appointments."""

from __future__ import annotations

import re
import secrets
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

SLOT_TIMES = ("09:00", "13:00", "16:00")
SEED_DAYS = 21
SLOT_FORMAT = "%Y-%m-%d %H:%M"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

SCHEMA_STATEMENTS = (
    "CREATE TABLE IF NOT EXISTS slots ("
    "slot TEXT PRIMARY KEY, booked INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS appointments ("
    "id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL, "
    "slot TEXT NOT NULL UNIQUE, summary TEXT NOT NULL, created_at TEXT NOT NULL)",
)


class BookingValidationError(ValueError):
    """Caller supplied bad booking data."""


class SlotUnavailableError(RuntimeError):
    """The requested slot does not exist, is in the past, or is already booked."""


@dataclass(frozen=True)
class Appointment:
    id: str
    name: str
    email: str
    slot: str
    summary: str
    created_at: str

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "name": self.name,
            "email": self.email,
            "slot": self.slot,
            "summary": self.summary,
            "created_at": self.created_at,
        }


class Database:
    """Small SQLite wrapper. Every query uses bound parameters."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA busy_timeout = 5000")
            yield conn
        finally:
            conn.close()

    def init(self, seed_days: int = SEED_DAYS, today: date | None = None) -> None:
        with self._connect() as conn:
            for statement in SCHEMA_STATEMENTS:
                conn.execute(statement)
        self.seed_slots(days=seed_days, start=today)

    def seed_slots(self, days: int = SEED_DAYS, start: date | None = None) -> int:
        """Create weekday slots for the next `days` days. Returns the number of new slots."""
        base = start or datetime.now().date()
        inserted = 0
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for offset in range(max(0, days)):
                    day = base + timedelta(days=offset)
                    if day.weekday() >= 5:
                        continue
                    for clock in SLOT_TIMES:
                        slot = day.isoformat() + " " + clock
                        cursor = conn.execute(
                            "INSERT OR IGNORE INTO slots (slot, booked) VALUES (?, 0)",
                            (slot,),
                        )
                        inserted += cursor.rowcount
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return inserted

    def list_open_slots(self, day: str, now: datetime | None = None) -> list[str]:
        parsed = date.fromisoformat(day)
        day_text = parsed.isoformat()
        cutoff = (now or datetime.now()).strftime(SLOT_FORMAT)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT slot FROM slots WHERE booked = 0 AND slot LIKE ? ORDER BY slot",
                (day_text + " %",),
            ).fetchall()
        return [row["slot"] for row in rows if row["slot"] > cutoff]

    def book(
        self,
        *,
        name: str,
        email: str,
        slot: str,
        summary: str,
        now: datetime | None = None,
    ) -> Appointment:
        clean_name = " ".join(name.split())
        clean_email = email.strip().lower()
        clean_summary = " ".join(summary.split())
        if not clean_name or len(clean_name) > 100:
            raise BookingValidationError("Name must be between 1 and 100 characters.")
        if not EMAIL_RE.match(clean_email) or len(clean_email) > 254:
            raise BookingValidationError("Email address looks invalid.")
        if not clean_summary or len(clean_summary) > 500:
            raise BookingValidationError("Summary must be between 1 and 500 characters.")
        try:
            slot_time = datetime.strptime(slot.strip(), SLOT_FORMAT)
        except ValueError as exc:
            raise BookingValidationError("Slot must use the format YYYY-MM-DD HH:MM.") from exc
        current = now or datetime.now()
        if slot_time <= current.replace(tzinfo=None):
            raise SlotUnavailableError("That slot is in the past. Please pick a future slot.")

        appointment = Appointment(
            id="APT-" + secrets.token_hex(3).upper(),
            name=clean_name,
            email=clean_email,
            slot=slot_time.strftime(SLOT_FORMAT),
            summary=clean_summary,
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT booked FROM slots WHERE slot = ?", (appointment.slot,)
                ).fetchone()
                if row is None or row["booked"]:
                    raise SlotUnavailableError("That slot is no longer open. Please pick another slot.")
                conn.execute(
                    "INSERT INTO appointments (id, name, email, slot, summary, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        appointment.id,
                        appointment.name,
                        appointment.email,
                        appointment.slot,
                        appointment.summary,
                        appointment.created_at,
                    ),
                )
                conn.execute(
                    "UPDATE slots SET booked = 1 WHERE slot = ?", (appointment.slot,)
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return appointment

    def list_appointments(self, limit: int = 25) -> list[Appointment]:
        safe_limit = max(1, min(int(limit), 100))
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, name, email, slot, summary, created_at FROM appointments "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        return [
            Appointment(
                id=row["id"],
                name=row["name"],
                email=row["email"],
                slot=row["slot"],
                summary=row["summary"],
                created_at=row["created_at"],
            )
            for row in rows
        ]
