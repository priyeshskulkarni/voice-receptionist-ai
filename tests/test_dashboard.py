"""Tests for the dashboard hub: cached state, broadcast fan-out, caps and pruning."""

from __future__ import annotations

import asyncio
import tempfile
import unittest

from app.dashboard import (
    MAX_RECENT_ENDED_CALLS,
    MAX_TOOL_ENTRIES,
    MAX_TRANSCRIPT_ENTRIES,
    SUBSCRIBER_QUEUE_SIZE,
    DashboardHub,
)
from app.db import Database


class DashboardHubTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(self.tmp.name + "/agent.db")
        self.db.init(seed_days=3)
        self.hub = DashboardHub(self.db)

    @staticmethod
    def drain(queue: asyncio.Queue) -> list[dict]:
        items = []
        while not queue.empty():
            items.append(queue.get_nowait())
        return items

    async def test_snapshot_shape_and_live_updates(self) -> None:
        queue = self.hub.subscribe()
        await self.hub.publish(
            "call_started", "CA-1", {"from": "+15550101", "to": "+15550199", "started_at": "2026-12-28T10:00:00+00:00"}
        )
        await self.hub.publish("status", "CA-1", {"status": "thinking"})
        await self.hub.publish("transcript", "CA-1", {"entry": {"role": "user", "text": "Hello", "ts": "t1"}})
        await self.hub.publish(
            "transcript", "CA-1", {"entry": {"role": "assistant", "text": "Hi there", "ts": "t2"}}
        )
        await self.hub.publish(
            "tool_call",
            "CA-1",
            {"tool_call": {"name": "check_availability", "ok": True, "duration_ms": 4, "summary": "3 open slot(s)"}},
        )
        await self.hub.publish("latency", "CA-1", {"first_token_ms": 420})
        await self.hub.publish("latency", "CA-1", {"first_token_ms": 310, "total_ms": 900})
        await self.hub.publish("latency", "CA-1", {"total_ms": 1200})

        snapshot = self.hub.snapshot()
        self.assertEqual(snapshot["type"], "snapshot")
        self.assertEqual(snapshot["appointments"], [])
        self.assertEqual(len(snapshot["calls"]), 1)
        call = snapshot["calls"][0]
        self.assertEqual(call["call_id"], "CA-1")
        self.assertTrue(call["active"])
        self.assertEqual(call["status"], "thinking")
        self.assertEqual(call["turn_count"], 1)
        self.assertEqual(len(call["transcript"]), 2)
        self.assertEqual(len(call["tool_calls"]), 1)
        self.assertEqual(call["latency"]["first_token_ms"], 310)
        self.assertEqual(call["latency"]["max_first_token_ms"], 420)
        self.assertEqual(call["latency"]["last_turn_ms"], 1200)

        events = self.drain(queue)
        self.assertEqual(events[0]["type"], "call_started")
        self.assertEqual(events[0]["call_id"], "CA-1")
        self.assertEqual(events[0]["from"], "+15550101")
        self.assertIn("ts", events[0])
        self.assertEqual(events[1], {**events[1], "type": "status", "status": "thinking"})
        self.assertEqual(len(events), 8)

        await self.hub.publish("call_ended", "CA-1", {"duration_seconds": 42.5, "ended_at": "2026-12-28T10:00:42+00:00"})
        call = self.hub.snapshot()["calls"][0]
        self.assertFalse(call["active"])
        self.assertEqual(call["status"], "ended")
        self.assertEqual(call["duration_seconds"], 42.5)

    async def test_unknown_call_events_are_ignored(self) -> None:
        await self.hub.publish("transcript", "missing", {"entry": {"role": "user", "text": "x"}})
        self.assertEqual(self.hub.snapshot()["calls"], [])

    async def test_unsubscribe_stops_delivery(self) -> None:
        queue = self.hub.subscribe()
        self.hub.unsubscribe(queue)
        await self.hub.publish("call_started", "CA-1", {"from": "+1"})
        self.assertTrue(queue.empty())

    async def test_slow_subscriber_drops_oldest_events(self) -> None:
        queue = self.hub.subscribe()
        for index in range(SUBSCRIBER_QUEUE_SIZE + 5):
            await self.hub.publish("status", "CA-1", {"status": "s" + str(index)})
        self.assertEqual(queue.qsize(), SUBSCRIBER_QUEUE_SIZE)
        first = queue.get_nowait()
        self.assertEqual(first["status"], "s5")

    async def test_transcript_and_tool_call_caps(self) -> None:
        await self.hub.publish("call_started", "CA-1", {"from": "+1"})
        for index in range(MAX_TRANSCRIPT_ENTRIES + 5):
            await self.hub.publish(
                "transcript", "CA-1", {"entry": {"role": "user", "text": "entry " + str(index)}}
            )
        for index in range(MAX_TOOL_ENTRIES + 5):
            await self.hub.publish(
                "tool_call",
                "CA-1",
                {"tool_call": {"name": "tool " + str(index), "ok": True, "duration_ms": 1, "summary": ""}},
            )
        call = self.hub.snapshot()["calls"][0]
        self.assertEqual(len(call["transcript"]), MAX_TRANSCRIPT_ENTRIES)
        self.assertEqual(call["transcript"][0]["text"], "entry 5")
        self.assertEqual(len(call["tool_calls"]), MAX_TOOL_ENTRIES)
        self.assertEqual(call["tool_calls"][0]["name"], "tool 5")

    async def test_ended_calls_are_pruned(self) -> None:
        for index in range(MAX_RECENT_ENDED_CALLS + 2):
            call_id = "CA-old-" + str(index)
            await self.hub.publish("call_started", call_id, {"from": "+1"})
            await self.hub.publish(
                "call_ended", call_id, {"ended_at": "2026-12-28T10:00:" + str(index).zfill(2) + "+00:00", "duration_seconds": 1.0}
            )
        await self.hub.publish("call_started", "CA-active", {"from": "+2"})
        calls = self.hub.snapshot()["calls"]
        self.assertEqual(len(calls), MAX_RECENT_ENDED_CALLS + 1)
        self.assertEqual(calls[0]["call_id"], "CA-active")
        self.assertTrue(calls[0]["active"])
        ids = {call["call_id"] for call in calls}
        self.assertNotIn("CA-old-0", ids)
        self.assertNotIn("CA-old-1", ids)

    async def test_publish_bad_data_is_safe(self) -> None:
        await self.hub.publish("call_started", "CA-1", {"from": "+1"})
        await self.hub.publish("transcript", "CA-1", {"entry": "not-a-dict"})
        await self.hub.publish("tool_call", "CA-1", {"tool_call": None})
        await self.hub.publish("latency", "CA-1", {"first_token_ms": "slow", "total_ms": None})
        call = self.hub.snapshot()["calls"][0]
        self.assertEqual(call["transcript"], [])
        self.assertEqual(call["tool_calls"], [])
        self.assertIsNone(call["latency"]["first_token_ms"])


if __name__ == "__main__":
    unittest.main()
