"""End-to-end WebSocket tests with TestClient: ConversationRelay frames and dashboard pushes."""

from __future__ import annotations

import json
import tempfile
import time
import unittest

from fastapi.testclient import TestClient

from app.db import Database
from app.llm import LLMUnavailableError
from app.main import create_app
from app.prompts import FALLBACK_LINE
from tests.helpers import ScriptedLLM, first_open_slot, make_settings, make_tool_call


def wait_for_state(client: TestClient, predicate, timeout: float = 3.0) -> dict:
    deadline = time.monotonic() + timeout
    state: dict = {}
    while time.monotonic() < deadline:
        state = client.get("/api/state").json()
        if predicate(state):
            return state
        time.sleep(0.02)
    raise AssertionError("Dashboard state never matched: " + json.dumps(state)[:600])


class RelaySocketTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def prepare(self, llm_factory) -> tuple[TestClient, str, str]:
        settings = make_settings(self.tmp.name)
        probe_db = Database(settings.database_path)
        probe_db.init()
        slot_date, slot = first_open_slot(settings, probe_db)
        app = create_app(settings, llm=llm_factory(slot_date, slot))
        return TestClient(app), slot_date, slot

    def test_dashboard_and_relay_flow_with_booking(self) -> None:
        def make_llm(slot_date: str, slot: str) -> ScriptedLLM:
            return ScriptedLLM(
                [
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
                    {"chunks": ["You're ", "booked!"]},
                ]
            )

        client, _slot_date, slot = self.prepare(make_llm)
        with client:
            with client.websocket_connect("/ws/dashboard") as dash:
                snapshot = dash.receive_json()
                self.assertEqual(snapshot["type"], "snapshot")
                self.assertEqual(snapshot["calls"], [])

                with client.websocket_connect("/ws/relay") as relay:
                    relay.send_json(
                        {
                            "type": "setup",
                            "callSid": "CA-ws-1",
                            "from": "+15550101",
                            "to": "+15550199",
                            "direction": "inbound",
                        }
                    )
                    first_event = dash.receive_json()
                    self.assertEqual(first_event["type"], "call_started")
                    self.assertEqual(first_event["call_id"], "CA-ws-1")

                    relay.send_json({"type": "prompt", "voicePrompt": "Book me please", "last": True})
                    messages = []
                    while True:
                        message = relay.receive_json()
                        messages.append(message)
                        if message.get("type") == "text" and message.get("last") is True:
                            break
                    spoken = "".join(m.get("token", "") for m in messages)
                    self.assertEqual(spoken, "You're booked!")
                    self.assertTrue(all(m.get("type") == "text" for m in messages))

                    state = wait_for_state(
                        client,
                        lambda s: len(s["appointments"]) == 1
                        and any(
                            c["call_id"] == "CA-ws-1" and c["status"] == "listening" and c["tool_calls"]
                            for c in s["calls"]
                        ),
                    )
                    appointment = state["appointments"][0]
                    self.assertEqual(appointment["slot"], slot)
                    self.assertEqual(appointment["email"], "ada@example.com")
                    call = next(c for c in state["calls"] if c["call_id"] == "CA-ws-1")
                    self.assertTrue(call["active"])
                    self.assertEqual(call["turn_count"], 1)
                    self.assertEqual(call["tool_calls"][0]["name"], "book_appointment")
                    self.assertTrue(call["tool_calls"][0]["ok"])
                    self.assertIsInstance(call["latency"]["first_token_ms"], int)
                    roles = [entry["role"] for entry in call["transcript"]]
                    self.assertEqual(roles, ["assistant", "user", "assistant"])

            ended_state = wait_for_state(
                client,
                lambda s: any(
                    c["call_id"] == "CA-ws-1" and c["active"] is False and c["status"] == "ended"
                    for c in s["calls"]
                ),
            )
            ended_call = next(c for c in ended_state["calls"] if c["call_id"] == "CA-ws-1")
            self.assertIsInstance(ended_call["duration_seconds"], (int, float))
            self.assertEqual(len(ended_state["appointments"]), 1)

    def test_ignores_bad_json_frame(self) -> None:
        client, _slot_date, _slot = self.prepare(lambda _d, _s: ScriptedLLM([{"chunks": ["Hi!"]}]))
        with client:
            with client.websocket_connect("/ws/relay") as relay:
                relay.send_text("this is not json")
                relay.send_json({"type": "setup", "callSid": "CA-ws-2", "from": "+15550101"})
                relay.send_json({"type": "prompt", "voicePrompt": "Hello", "last": True})
                first = relay.receive_json()
                self.assertEqual(first, {"type": "text", "token": "Hi!", "last": False, "preemptible": True})
                final = relay.receive_json()
                self.assertEqual(final, {"type": "text", "token": "", "last": True, "preemptible": False})

    def test_fallback_speech_when_llm_is_down(self) -> None:
        def make_llm(_d: str, _s: str) -> ScriptedLLM:
            return ScriptedLLM([{"chunks": [], "raises": LLMUnavailableError("provider down")}])

        client, _slot_date, _slot = self.prepare(make_llm)
        with client:
            with client.websocket_connect("/ws/relay") as relay:
                relay.send_json({"type": "setup", "callSid": "CA-ws-3", "from": "+15550101"})
                relay.send_json({"type": "prompt", "voicePrompt": "Are you there?", "last": True})
                message = relay.receive_json()
                self.assertEqual(
                    message,
                    {"type": "text", "token": FALLBACK_LINE, "last": True, "preemptible": False},
                )

    def test_connect_and_disconnect_without_messages(self) -> None:
        client, _slot_date, _slot = self.prepare(lambda _d, _s: ScriptedLLM([]))
        with client:
            with client.websocket_connect("/ws/relay") as relay:
                relay.send_json({"type": "setup", "callSid": "CA-ws-4", "from": "+15550101"})
            wait_for_state(
                client,
                lambda s: any(
                    c["call_id"] == "CA-ws-4" and c["active"] is False for c in s["calls"]
                ),
            )
            with client.websocket_connect("/ws/relay"):
                pass
            final_state = client.get("/api/state").json()
            self.assertEqual(len(final_state["appointments"]), 0)

    def test_dashboard_reports_errors_without_crashing_relay(self) -> None:
        client, _slot_date, _slot = self.prepare(lambda _d, _s: ScriptedLLM([]))
        with client:
            with client.websocket_connect("/ws/relay") as relay:
                relay.send_json({"type": "setup", "callSid": "CA-ws-5", "from": "+15550101"})
                relay.send_json({"type": "error", "description": "stt hiccup"})
                relay.send_json({"type": "dtmf", "digit": "1"})
                relay.send_json({"type": "prompt", "voicePrompt": "   ", "last": True})
                relay.send_json({"type": "unknown", "value": 1})
                state = wait_for_state(
                    client,
                    lambda s: any(c["call_id"] == "CA-ws-5" and c["status"] == "greeting" for c in s["calls"]),
                )
                call = next(c for c in state["calls"] if c["call_id"] == "CA-ws-5")
                self.assertEqual(call["status"], "greeting")
                self.assertEqual(len(call["transcript"]), 1)


if __name__ == "__main__":
    unittest.main()
