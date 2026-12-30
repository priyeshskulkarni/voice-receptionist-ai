"""Tests for tool execution against SQLite, the FAQ file and the booking webhook."""

from __future__ import annotations

import json
import tempfile
import unittest
from unittest import mock

import httpx

from app.db import Database
from app.faq import FAQKnowledgeBase
from app.tools import ToolRunner
from tests.helpers import REAL_FAQ_PATH, first_open_slot, make_settings


class ToolRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = make_settings(self.tmp.name)
        self.db = Database(self.settings.database_path)
        self.db.init()
        self.faq = FAQKnowledgeBase.load(REAL_FAQ_PATH)
        self.slot_date, self.slot = first_open_slot(self.settings, self.db)
        self.tools = ToolRunner(settings=self.settings, db=self.db, faq=self.faq)

    async def test_check_availability_returns_open_slots(self) -> None:
        result = await self.tools.execute("check_availability", json.dumps({"date": self.slot_date}))
        self.assertTrue(result["ok"])
        self.assertEqual(result["date"], self.slot_date)
        self.assertIn(self.slot, result["slots"])

    async def test_check_availability_closed_day(self) -> None:
        result = await self.tools.execute("check_availability", json.dumps({"date": "2020-01-04"}))
        self.assertTrue(result["ok"])
        self.assertEqual(result["slots"], [])
        self.assertIn("No open slots", result["message"])

    async def test_check_availability_invalid_arguments(self) -> None:
        bad_date = await self.tools.execute("check_availability", json.dumps({"date": "2030-13-40"}))
        self.assertFalse(bad_date["ok"])
        self.assertIn("Invalid date", bad_date["error"])
        wrong_shape = await self.tools.execute("check_availability", json.dumps({"year": 2030}))
        self.assertFalse(wrong_shape["ok"])
        extra_key = await self.tools.execute("check_availability", json.dumps({"date": self.slot_date, "x": 1}))
        self.assertFalse(extra_key["ok"])

    async def test_lookup_faq_grounded(self) -> None:
        result = await self.tools.execute("lookup_faq", json.dumps({"query": "How much does a project cost?"}))
        self.assertTrue(result["ok"])
        self.assertTrue(result["grounded"])
        self.assertEqual(result["matches"][0]["id"], "pricing-overview")

    async def test_lookup_faq_unknown_is_not_grounded(self) -> None:
        result = await self.tools.execute("lookup_faq", json.dumps({"query": "Do you fix bicycles?"}))
        self.assertTrue(result["ok"])
        self.assertFalse(result["grounded"])
        self.assertEqual(result["matches"], [])

    async def test_book_appointment_without_webhook(self) -> None:
        args = {
            "name": "Ada Lovelace",
            "email": "ada@example.com",
            "slot": self.slot,
            "summary": "Voice agent for a dental clinic",
        }
        result = await self.tools.execute("book_appointment", json.dumps(args))
        self.assertTrue(result["ok"])
        self.assertEqual(result["webhook"], "disabled")
        self.assertTrue(result["appointment"]["id"].startswith("APT-"))
        self.assertEqual(result["appointment"]["slot"], self.slot)
        self.assertEqual(len(self.db.list_appointments()), 1)

    async def test_double_booking_returns_error(self) -> None:
        args = {"name": "Ada", "email": "ada@example.com", "slot": self.slot, "summary": "Demo"}
        first = await self.tools.execute("book_appointment", json.dumps(args))
        self.assertTrue(first["ok"])
        second = await self.tools.execute("book_appointment", json.dumps(args))
        self.assertFalse(second["ok"])
        self.assertIn("no longer open", second["error"])

    async def test_book_appointment_invalid_email(self) -> None:
        args = {"name": "Ada", "email": "wrong", "slot": self.slot, "summary": "Demo"}
        result = await self.tools.execute("book_appointment", json.dumps(args))
        self.assertFalse(result["ok"])
        self.assertIn("Invalid arguments", result["error"])
        self.assertEqual(len(self.db.list_appointments()), 0)

    async def test_webhook_delivered(self) -> None:
        captured: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append({"url": str(request.url), "body": json.loads(request.content.decode("utf-8"))})
            return httpx.Response(200, json={"ok": True})

        settings = make_settings(
            self.tmp.name,
            booking_webhook_url="https://hooks.example.test/booking",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            tools = ToolRunner(settings=settings, db=self.db, faq=self.faq, http_client=client)
            args = {"name": "Ada", "email": "ada@example.com", "slot": self.slot, "summary": "Webhook test"}
            result = await tools.execute("book_appointment", json.dumps(args))
        self.assertTrue(result["ok"])
        self.assertEqual(result["webhook"], "delivered")
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["url"], "https://hooks.example.test/booking")
        self.assertEqual(captured[0]["body"]["event"], "appointment_booked")
        self.assertEqual(captured[0]["body"]["appointment"]["id"], result["appointment"]["id"])

    async def test_webhook_failure_keeps_booking(self) -> None:
        attempts = {"count": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            attempts["count"] += 1
            return httpx.Response(503)

        settings = make_settings(self.tmp.name, booking_webhook_url="https://hooks.example.test/booking")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            tools = ToolRunner(settings=settings, db=self.db, faq=self.faq, http_client=client)
            args = {"name": "Ada", "email": "ada@example.com", "slot": self.slot, "summary": "Retry test"}
            result = await tools.execute("book_appointment", json.dumps(args))
        self.assertTrue(result["ok"])
        self.assertEqual(result["webhook"], "failed")
        self.assertEqual(attempts["count"], 2)
        self.assertEqual(len(self.db.list_appointments()), 1)

    async def test_webhook_connection_error_keeps_booking(self) -> None:
        attempts = {"count": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            attempts["count"] += 1
            raise httpx.ConnectError("network down", request=request)

        settings = make_settings(self.tmp.name, booking_webhook_url="https://hooks.example.test/booking")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            tools = ToolRunner(settings=settings, db=self.db, faq=self.faq, http_client=client)
            args = {"name": "Ada", "email": "ada@example.com", "slot": self.slot, "summary": "Error test"}
            result = await tools.execute("book_appointment", json.dumps(args))
        self.assertTrue(result["ok"])
        self.assertEqual(result["webhook"], "failed")
        self.assertEqual(attempts["count"], 2)

    async def test_unknown_tool_and_bad_arguments(self) -> None:
        unknown = await self.tools.execute("delete_database", "{}")
        self.assertFalse(unknown["ok"])
        self.assertIn("Unknown tool", unknown["error"])
        bad_json = await self.tools.execute("lookup_faq", "{not json")
        self.assertFalse(bad_json["ok"])
        self.assertIn("not valid JSON", bad_json["error"])
        not_object = await self.tools.execute("lookup_faq", '["pricing"]')
        self.assertFalse(not_object["ok"])
        self.assertIn("JSON object", not_object["error"])

    async def test_unexpected_internal_error_is_contained(self) -> None:
        with mock.patch.object(self.db, "book", side_effect=RuntimeError("disk on fire")):
            args = {"name": "Ada", "email": "ada@example.com", "slot": self.slot, "summary": "Boom"}
            result = await self.tools.execute("book_appointment", json.dumps(args))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "The tool is temporarily unavailable.")


if __name__ == "__main__":
    unittest.main()
