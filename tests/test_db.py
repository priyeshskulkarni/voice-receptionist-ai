"""Tests for SQLite slots and appointments."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from app.db import BookingValidationError, Database, SlotUnavailableError

MONDAY = date(2026, 1, 5)


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(Path(self.tmp.name) / "agent.db")
        self.db.init(seed_days=7, today=MONDAY)

    def test_seeds_weekday_slots_only(self) -> None:
        self.assertEqual(
            self.db.list_open_slots("2026-01-05", now=datetime(2026, 1, 1)),
            ["2026-01-05 09:00", "2026-01-05 13:00", "2026-01-05 16:00"],
        )
        self.assertEqual(self.db.list_open_slots("2026-01-10", now=datetime(2026, 1, 1)), [])
        self.assertEqual(self.db.list_open_slots("2026-01-11", now=datetime(2026, 1, 1)), [])

    def test_reseeding_is_idempotent(self) -> None:
        inserted_again = self.db.seed_slots(days=7, start=MONDAY)
        self.assertEqual(inserted_again, 0)
        self.assertEqual(len(self.db.list_open_slots("2026-01-06", now=datetime(2026, 1, 1))), 3)

    def test_past_slots_are_filtered_out(self) -> None:
        slots = self.db.list_open_slots("2026-01-05", now=datetime(2026, 1, 5, 10, 0))
        self.assertEqual(slots, ["2026-01-05 13:00", "2026-01-05 16:00"])

    def test_invalid_date_raises(self) -> None:
        with self.assertRaises(ValueError):
            self.db.list_open_slots("01/05/2026")

    def test_book_persists_and_marks_slot(self) -> None:
        appointment = self.db.book(
            name="  Ada   Lovelace ",
            email="Ada@Example.COM",
            slot="2026-01-05 09:00",
            summary="  Website rebuild ",
            now=datetime(2026, 1, 1),
        )
        self.assertTrue(appointment.id.startswith("APT-"))
        self.assertEqual(appointment.name, "Ada Lovelace")
        self.assertEqual(appointment.email, "ada@example.com")
        self.assertEqual(appointment.summary, "Website rebuild")
        self.assertEqual(appointment.slot, "2026-01-05 09:00")

        remaining = self.db.list_open_slots("2026-01-05", now=datetime(2026, 1, 1))
        self.assertNotIn("2026-01-05 09:00", remaining)
        self.assertEqual(len(remaining), 2)

        reopened = Database(Path(self.tmp.name) / "agent.db")
        saved = reopened.list_appointments()
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].id, appointment.id)
        self.assertEqual(saved[0].to_dict()["email"], "ada@example.com")

    def test_double_booking_same_slot_fails(self) -> None:
        self.db.book(name="First", email="first@example.com", slot="2026-01-05 09:00", summary="A", now=datetime(2026, 1, 1))
        with self.assertRaises(SlotUnavailableError):
            self.db.book(name="Second", email="second@example.com", slot="2026-01-05 09:00", summary="B", now=datetime(2026, 1, 1))
        self.assertEqual(len(self.db.list_appointments()), 1)

    def test_unknown_slot_fails(self) -> None:
        with self.assertRaises(SlotUnavailableError):
            self.db.book(name="Ada", email="ada@example.com", slot="2026-01-05 10:30", summary="A", now=datetime(2026, 1, 1))

    def test_past_slot_booking_fails(self) -> None:
        with self.assertRaises(SlotUnavailableError):
            self.db.book(name="Ada", email="ada@example.com", slot="2026-01-05 09:00", summary="A", now=datetime(2026, 1, 5, 10, 0))

    def test_booking_validation(self) -> None:
        cases = [
            {"name": "   ", "email": "ada@example.com", "slot": "2026-01-05 09:00", "summary": "A"},
            {"name": "Ada", "email": "not-an-email", "slot": "2026-01-05 09:00", "summary": "A"},
            {"name": "Ada", "email": "ada@example.com", "slot": "2026-01-05 09:00", "summary": "  "},
            {"name": "Ada", "email": "ada@example.com", "slot": "tomorrow", "summary": "A"},
            {"name": "Ada", "email": "ada@example.com", "slot": "2026-01-05 09:00", "summary": "x" * 501},
        ]
        for case in cases:
            with self.subTest(case=case):
                with self.assertRaises(BookingValidationError):
                    self.db.book(now=datetime(2026, 1, 1), **case)

    def test_list_appointments_newest_first_and_limited(self) -> None:
        for index, clock in enumerate(("09:00", "13:00", "16:00")):
            self.db.book(
                name="Guest " + str(index),
                email="guest" + str(index) + "@example.com",
                slot="2026-01-06 " + clock,
                summary="Task " + str(index),
                now=datetime(2026, 1, 1),
            )
        everything = self.db.list_appointments()
        self.assertEqual(len(everything), 3)
        limited = self.db.list_appointments(limit=2)
        self.assertEqual(len(limited), 2)
        self.assertEqual(limited, everything[:2])


if __name__ == "__main__":
    unittest.main()
