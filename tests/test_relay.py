"""Tests for the ConversationRelay session: streaming, tools, barge-in, fallback."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from typing import Any

from app.config import Settings
from app.dashboard import DashboardHub
from app.db import Database
from app.faq import FAQKnowledgeBase
from app.llm import LLMUnavailableError
from app.prompts import FALLBACK_LINE
from app.relay import RelaySession
from app.tools import ToolRunner
from tests.helpers import (
    REAL_FAQ_PATH,
    ScriptedLLM,
    first_open_slot,
    make_settings,
    make_tool_call,
)


class RelaySessionTests(unittest.IsolatedAsyncioTestCase):
    def build_session(self, llm: Any, *, send_raises: bool = False, **overrides: Any):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings = make_settings(tmp.name, **overrides)
        db = Database(settings.database_path)
        db.init()
        faq = FAQKnowledgeBase.load(REAL_FAQ_PATH)
        tools = ToolRunner(settings=settings, db=db, faq=faq)
        hub = DashboardHub(db)
        sent: list[dict[str, Any]] = []

        async def send_json(payload: dict[str, Any]) -> None:
            if send_raises:
                raise RuntimeError("socket closed")
            sent.append(payload)

        session = RelaySession(
            settings=settings, db=db, llm=llm, tools=tools, hub=hub, send_json=send_json
        )
        return session, sent, hub, db, settings

    @staticmethod
    def tokens(sent: list[dict[str, Any]]) -> list[str]:
        return [item["token"] for item in sent if item.get("type") == "text"]

    @staticmethod
    def drain(queue: asyncio.Queue) -> list[dict[str, Any]]:
        events = []
        while not queue.empty():
            events.append(queue.get_nowait())
        return events

    async def setup_call(self, session: RelaySession, call_sid: str = "CA-test-1") -> None:
        await session.handle_message(
            {"type": "setup", "callSid": call_sid, "from": "+15550101", "to": "+15550199"}
        )

    async def test_setup_and_prompt_streams_reply(self) -> None:
        llm = ScriptedLLM([{"chunks": ["Hi ", "there!"]}])
        session, sent, hub, _db, _settings = self.build_session(llm)
        await self.setup_call(session)
        self.assertEqual(session.call_id, "CA-test-1")
        self.assertEqual(sent, [])

        await session.handle_message({"type": "prompt", "voicePrompt": "I need a website", "last": True})
        task = session._turn_task
        await task

        self.assertEqual(
            sent,
            [
                {"type": "text", "token": "Hi ", "last": False, "preemptible": True},
                {"type": "text", "token": "there!", "last": False, "preemptible": True},
                {"type": "text", "token": "", "last": True, "preemptible": False},
            ],
        )
        roles = [entry["role"] for entry in session.transcript]
        self.assertEqual(roles, ["assistant", "user", "assistant"])
        self.assertEqual(session.transcript[0]["source"], "greeting")
        self.assertEqual(session.transcript[1]["text"], "I need a website")
        self.assertEqual(session.transcript[2]["text"], "Hi there!")
        self.assertEqual(session.messages[2], {"role": "user", "content": "I need a website"})
        self.assertEqual(session.messages[3], {"role": "assistant", "content": "Hi there!"})

        call = hub.snapshot()["calls"][0]
        self.assertTrue(call["active"])
        self.assertEqual(call["status"], "listening")
        self.assertEqual(call["turn_count"], 1)
        self.assertIsInstance(call["latency"]["first_token_ms"], int)
        self.assertIsInstance(call["latency"]["last_turn_ms"], int)
        self.assertEqual(call["transcript"][0]["text"], Settings().welcome_greeting)

    async def test_partial_and_empty_prompts_are_ignored(self) -> None:
        llm = ScriptedLLM([{"chunks": ["Never used"]}])
        session, sent, _hub, _db, _settings = self.build_session(llm)
        await self.setup_call(session)
        await session.handle_message({"type": "prompt", "voicePrompt": "Hello", "last": False})
        await session.handle_message({"type": "prompt", "voicePrompt": "   ", "last": True})
        self.assertIsNone(session._turn_task)
        self.assertEqual(sent, [])
        self.assertEqual(llm.calls, [])
        self.assertEqual(len(session.transcript), 1)

    async def test_prompt_without_setup_creates_call(self) -> None:
        llm = ScriptedLLM([{"chunks": ["Welcome!"]}])
        session, sent, hub, _db, _settings = self.build_session(llm)
        await session.handle_message({"type": "prompt", "voicePrompt": "Hello?", "last": True})
        await session._turn_task
        self.assertTrue(session.call_id)
        self.assertEqual(self.tokens(sent), ["Welcome!", ""])
        call = hub.snapshot()["calls"][0]
        self.assertEqual(call["status"], "listening")

    async def test_check_availability_tool_round(self) -> None:
        llm = ScriptedLLM([])
        session, sent, hub, db, settings = self.build_session(llm)
        slot_date, _slot = first_open_slot(settings, db)
        llm.turns = [
            {"chunks": [], "tool_calls": [make_tool_call("call_1", "check_availability", {"date": slot_date})]},
            {"chunks": ["We have an opening at 9 AM."]},
        ]
        await self.setup_call(session)
        await session.handle_message({"type": "prompt", "voicePrompt": "Any slots tomorrow?", "last": True})
        await session._turn_task

        self.assertEqual(len(llm.calls), 2)
        second_messages = llm.calls[1]["messages"]
        self.assertEqual(second_messages[-2]["role"], "assistant")
        self.assertEqual(second_messages[-2]["tool_calls"][0]["function"]["name"], "check_availability")
        self.assertEqual(second_messages[-1]["role"], "tool")
        self.assertEqual(second_messages[-1]["tool_call_id"], "call_1")
        self.assertIn('"ok": true', second_messages[-1]["content"])
        self.assertIn(slot_date, second_messages[-1]["content"])
        self.assertEqual(self.tokens(sent)[-2:], ["We have an opening at 9 AM.", ""])

        call = hub.snapshot()["calls"][0]
        self.assertEqual(len(call["tool_calls"]), 1)
        tool = call["tool_calls"][0]
        self.assertEqual(tool["name"], "check_availability")
        self.assertTrue(tool["ok"])
        self.assertIsInstance(tool["duration_ms"], int)
        self.assertGreaterEqual(tool["duration_ms"], 0)
        self.assertIn("open slot(s)", tool["summary"])
        self.assertEqual(tool["arguments"], {"date": slot_date})

    async def test_booking_tool_publishes_appointment(self) -> None:
        llm = ScriptedLLM([])
        session, _sent, hub, db, settings = self.build_session(llm)
        slot_date, slot = first_open_slot(settings, db)
        queue = hub.subscribe()
        llm.turns = [
            {
                "chunks": [],
                "tool_calls": [
                    make_tool_call(
                        "call_1",
                        "book_appointment",
                        {
                            "name": "Ada Lovelace",
                            "email": "ada@example.com",
                            "slot": slot,
                            "summary": "Voice agent demo",
                        },
                    )
                ],
            },
            {"chunks": ["You are booked for " + slot + "."]},
        ]
        await self.setup_call(session)
        await session.handle_message({"type": "prompt", "voicePrompt": "Book it", "last": True})
        await session._turn_task

        snapshot = hub.snapshot()
        self.assertEqual(len(snapshot["appointments"]), 1)
        appointment = snapshot["appointments"][0]
        self.assertEqual(appointment["slot"], slot)
        self.assertEqual(appointment["email"], "ada@example.com")
        self.assertEqual(appointment["name"], "Ada Lovelace")
        events = self.drain(queue)
        booked_events = [event for event in events if event["type"] == "appointment_booked"]
        self.assertEqual(len(booked_events), 1)
        self.assertEqual(booked_events[0]["appointment"]["id"], appointment["id"])
        tool = snapshot["calls"][0]["tool_calls"][0]
        self.assertTrue(tool["ok"])
        self.assertIn("Booked APT-", tool["summary"])
        self.assertIn(slot, tool["summary"])

    async def test_lookup_faq_tool_round(self) -> None:
        llm = ScriptedLLM([])
        session, _sent, hub, _db, _settings = self.build_session(llm)
        llm.turns = [
            {"chunks": [], "tool_calls": [make_tool_call("call_1", "lookup_faq", {"query": "How much does a project cost?"})]},
            {"chunks": ["A focused sprint starts at 1,500 US dollars."]},
        ]
        await self.setup_call(session)
        await session.handle_message({"type": "prompt", "voicePrompt": "What is your pricing?", "last": True})
        await session._turn_task
        tool_message = llm.calls[1]["messages"][-1]
        self.assertEqual(tool_message["role"], "tool")
        self.assertIn('"grounded": true', tool_message["content"])
        self.assertIn("pricing-overview", tool_message["content"])
        tool = hub.snapshot()["calls"][0]["tool_calls"][0]
        self.assertTrue(tool["ok"])
        self.assertTrue(tool["summary"].endswith("FAQ match(es)"))

    async def test_tool_error_is_returned_to_model(self) -> None:
        llm = ScriptedLLM([])
        session, _sent, hub, _db, _settings = self.build_session(llm)
        llm.turns = [
            {"chunks": [], "tool_calls": [make_tool_call("call_bad", "lookup_faq", {})]},
            {"chunks": ["Sorry, let me try that again."]},
        ]
        await self.setup_call(session)
        await session.handle_message({"type": "prompt", "voicePrompt": "Pricing?", "last": True})
        await session._turn_task
        tool_message = llm.calls[1]["messages"][-1]
        self.assertIn('"ok": false', tool_message["content"])
        self.assertIn("Invalid arguments for lookup_faq", tool_message["content"])
        tool = hub.snapshot()["calls"][0]["tool_calls"][0]
        self.assertFalse(tool["ok"])
        self.assertIn("Invalid arguments", tool["summary"])

    async def test_barge_in_stops_generation_and_next_turn_works(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        llm = ScriptedLLM(
            [
                {"chunks": ["Hello ", "and welcome to the studio."], "hold_after": 0, "started": started, "release": release},
                {"chunks": ["Sure, let's book it."]},
            ]
        )
        session, sent, hub, _db, _settings = self.build_session(llm)
        await self.setup_call(session)
        await session.handle_message({"type": "prompt", "voicePrompt": "Hi, I need a website", "last": True})
        await asyncio.wait_for(started.wait(), timeout=1.0)
        self.assertEqual(self.tokens(sent), ["Hello "])

        await session.handle_message({"type": "interrupt", "utteranceUntilInterrupt": "Hello"})
        self.assertEqual(self.tokens(sent), ["Hello "])
        self.assertFalse(any(item.get("last") is True for item in sent))
        self.assertEqual(session.status, "listening")
        self.assertTrue(session.transcript[-1]["interrupted"])
        self.assertEqual(session.transcript[-1]["text"], "Hello")
        self.assertEqual(session.messages[-1], {"role": "assistant", "content": "Hello"})

        await session.handle_message({"type": "prompt", "voicePrompt": "Actually, book me please", "last": True})
        await session._turn_task
        self.assertEqual(self.tokens(sent), ["Hello ", "Sure, let's book it.", ""])
        self.assertEqual(sent[-1]["last"], True)
        roles = [entry["role"] for entry in session.transcript]
        self.assertEqual(roles, ["assistant", "user", "assistant", "user", "assistant"])
        history_roles = [message["role"] for message in llm.calls[1]["messages"]]
        self.assertEqual(history_roles, ["system", "system", "user", "assistant", "user"])
        self.assertEqual(hub.snapshot()["calls"][0]["status"], "listening")

    async def test_interrupt_when_idle_is_safe(self) -> None:
        llm = ScriptedLLM([])
        session, sent, _hub, _db, _settings = self.build_session(llm)
        await self.setup_call(session)
        before = len(session.transcript)
        await session.handle_message({"type": "interrupt", "utteranceUntilInterrupt": ""})
        self.assertEqual(session.status, "listening")
        self.assertEqual(session.transcript[:before], session.transcript[:before])
        self.assertEqual(len(session.transcript), before)
        self.assertEqual(sent, [])

    async def test_llm_unavailable_sends_fallback(self) -> None:
        llm = ScriptedLLM([{"chunks": [], "raises": LLMUnavailableError("down")}])
        session, sent, hub, _db, _settings = self.build_session(llm)
        queue = hub.subscribe()
        await self.setup_call(session)
        await session.handle_message({"type": "prompt", "voicePrompt": "Hello?", "last": True})
        await session._turn_task
        self.assertEqual(
            sent, [{"type": "text", "token": FALLBACK_LINE, "last": True, "preemptible": False}]
        )
        self.assertEqual(session.transcript[-1]["source"], "fallback")
        self.assertEqual(session.transcript[-1]["text"], FALLBACK_LINE)
        self.assertEqual(hub.snapshot()["calls"][0]["status"], "listening")
        event_types = [event["type"] for event in self.drain(queue)]
        self.assertIn("fallback", event_types)

    async def test_llm_error_after_partial_tokens_sends_fallback(self) -> None:
        llm = ScriptedLLM([{"chunks": ["Let me check "], "raises": LLMUnavailableError("drop")}])
        session, sent, hub, _db, _settings = self.build_session(llm)
        await self.setup_call(session)
        await session.handle_message({"type": "prompt", "voicePrompt": "Check please", "last": True})
        await session._turn_task
        self.assertEqual(self.tokens(sent), ["Let me check ", FALLBACK_LINE])
        self.assertEqual(sent[-1]["last"], True)
        sources = [entry.get("source", "") for entry in session.transcript[-2:]]
        self.assertEqual(sources, ["partial", "fallback"])
        self.assertEqual(session.messages[-2], {"role": "assistant", "content": "Let me check"})
        self.assertEqual(session.messages[-1], {"role": "assistant", "content": FALLBACK_LINE})
        self.assertEqual(hub.snapshot()["calls"][0]["status"], "listening")

    async def test_turn_timeout_sends_fallback(self) -> None:
        release = asyncio.Event()
        started = asyncio.Event()
        llm = ScriptedLLM([{"chunks": ["Slow "], "hold_after": 0, "started": started, "release": release}])
        session, sent, hub, _db, _settings = self.build_session(llm, turn_deadline_seconds=0.05)
        await self.setup_call(session)
        await session.handle_message({"type": "prompt", "voicePrompt": "Hello", "last": True})
        task = session._turn_task
        await asyncio.wait_for(task, timeout=1.0)
        self.assertEqual(self.tokens(sent), ["Slow ", FALLBACK_LINE])
        self.assertEqual(session.transcript[-1]["source"], "fallback")
        self.assertEqual(hub.snapshot()["calls"][0]["status"], "listening")

    async def test_empty_llm_reply_sends_fallback(self) -> None:
        llm = ScriptedLLM([{"chunks": []}])
        session, sent, _hub, _db, _settings = self.build_session(llm)
        await self.setup_call(session)
        await session.handle_message({"type": "prompt", "voicePrompt": "Hello", "last": True})
        await session._turn_task
        self.assertEqual(sent, [{"type": "text", "token": FALLBACK_LINE, "last": True, "preemptible": False}])

    async def test_tool_round_limit_falls_back(self) -> None:
        llm = ScriptedLLM(
            [
                {"chunks": [], "tool_calls": [make_tool_call("call_1", "check_availability", {"date": "2030-01-07"})]},
            ]
        )
        session, sent, hub, _db, _settings = self.build_session(llm, max_tool_rounds=0)
        await self.setup_call(session)
        await session.handle_message({"type": "prompt", "voicePrompt": "Slots?", "last": True})
        await session._turn_task
        self.assertEqual(len(llm.calls), 1)
        self.assertEqual(hub.snapshot()["calls"][0]["tool_calls"], [])
        self.assertEqual(sent[-1]["token"], FALLBACK_LINE)

    async def test_other_message_types_are_safe(self) -> None:
        llm = ScriptedLLM([])
        session, sent, _hub, _db, _settings = self.build_session(llm)
        await self.setup_call(session)
        await session.handle_message({"type": "dtmf", "digit": "1"})
        await session.handle_message({"type": "error", "description": "minor"})
        await session.handle_message({"type": "info", "name": "config-updated"})
        await session.handle_message({"type": "unknown-type"})
        await session.handle_message({})
        await session.handle_message("not a dict")  # type: ignore[arg-type]
        self.assertEqual(sent, [])
        self.assertEqual(session.status, "greeting")

    async def test_close_cancels_active_turn_and_ends_call(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        llm = ScriptedLLM([{"chunks": ["Hello ", "again"], "hold_after": 0, "started": started, "release": release}])
        session, sent, hub, _db, _settings = self.build_session(llm)
        await self.setup_call(session, call_sid="CA-close-1")
        await session.handle_message({"type": "prompt", "voicePrompt": "Hi", "last": True})
        await asyncio.wait_for(started.wait(), timeout=1.0)
        await session.close()
        self.assertEqual(self.tokens(sent), ["Hello "])
        self.assertFalse(any(item.get("last") is True for item in sent))
        self.assertTrue(session.transcript[-1]["interrupted"])
        call = hub.snapshot()["calls"][0]
        self.assertFalse(call["active"])
        self.assertEqual(call["status"], "ended")
        self.assertIsInstance(call["duration_seconds"], (int, float))
        await session.close()  # idempotent

    async def test_send_failure_does_not_crash_turn(self) -> None:
        llm = ScriptedLLM([{"chunks": ["Hi"]}])
        session, _sent, hub, _db, _settings = self.build_session(llm, send_raises=True)
        await self.setup_call(session)
        await session.handle_message({"type": "prompt", "voicePrompt": "Hello", "last": True})
        await session._turn_task
        snapshot = hub.snapshot()
        self.assertEqual(snapshot["calls"][0]["status"], "listening")
        self.assertEqual(session.transcript[-1]["text"], "Hi")

    async def test_repair_history_closes_pending_tool_calls(self) -> None:
        llm = ScriptedLLM([])
        session, _sent, _hub, _db, _settings = self.build_session(llm)
        session._pending_tool_ids = ["call_a", "call_b"]
        session._repair_history()
        self.assertEqual(session._pending_tool_ids, [])
        self.assertEqual(len(session.messages), 2)
        self.assertEqual(session.messages[0]["role"], "tool")
        self.assertEqual(session.messages[0]["tool_call_id"], "call_a")
        self.assertIn('"ok": false', session.messages[0]["content"])
        self.assertEqual(session.messages[1]["tool_call_id"], "call_b")

    def test_helpers_cover_summary_variants(self) -> None:
        from app.relay import _safe_arguments, _summarize_outcome

        self.assertEqual(_safe_arguments("{broken"), {})
        self.assertEqual(_safe_arguments('["a"]'), {})
        self.assertEqual(_safe_arguments('{"x": 1}'), {"x": 1})
        self.assertEqual(_summarize_outcome({"ok": False, "error": "boom"}), "boom")
        self.assertEqual(_summarize_outcome({"ok": False}), "Tool failed")
        self.assertEqual(_summarize_outcome({"ok": True, "slots": [], "date": "2030-01-07"}), "0 open slot(s) on 2030-01-07")
        self.assertEqual(_summarize_outcome({"ok": True, "matches": [{}, {}]}), "2 FAQ match(es)")


if __name__ == "__main__":
    unittest.main()
