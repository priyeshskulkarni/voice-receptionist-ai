"""In-memory live-call state and WebSocket fan-out for the dashboard."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from .db import Database

LOGGER = logging.getLogger(__name__)

MAX_TRANSCRIPT_ENTRIES = 200
MAX_TOOL_ENTRIES = 50
MAX_RECENT_ENDED_CALLS = 10
SUBSCRIBER_QUEUE_SIZE = 256


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DashboardHub:
    """Keeps call state for late-joining dashboards and pushes events to all clients."""

    def __init__(self, db: Database):
        self._db = db
        self._calls: dict[str, dict[str, Any]] = {}
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=SUBSCRIBER_QUEUE_SIZE)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(queue)

    def snapshot(self) -> dict[str, Any]:
        calls = sorted(
            self._calls.values(),
            key=lambda call: (not call.get("active", False), str(call.get("started_at", ""))),
        )
        appointments = [appointment.to_dict() for appointment in self._db.list_appointments(limit=25)]
        return {
            "type": "snapshot",
            "server_time": utc_now(),
            "calls": calls,
            "appointments": appointments,
        }

    async def publish(self, event_type: str, call_id: str, data: dict[str, Any]) -> None:
        """Update cached state, then push the event to every dashboard subscriber."""
        event: dict[str, Any] = {"type": event_type, "call_id": call_id, "ts": utc_now()}
        event.update(data)
        self._apply(event_type, call_id, data)
        self._broadcast(event)

    def _broadcast(self, event: dict[str, Any]) -> None:
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                LOGGER.debug("Dashboard subscriber queue is full; dropping event")

    def _apply(self, event_type: str, call_id: str, data: dict[str, Any]) -> None:
        if event_type == "call_started":
            self._calls[call_id] = {
                "call_id": call_id,
                "from": data.get("from", "unknown"),
                "to": data.get("to", ""),
                "direction": data.get("direction", "inbound"),
                "started_at": data.get("started_at", utc_now()),
                "ended_at": None,
                "duration_seconds": None,
                "status": "greeting",
                "active": True,
                "turn_count": 0,
                "transcript": [],
                "tool_calls": [],
                "latency": {
                    "first_token_ms": None,
                    "last_turn_ms": None,
                    "max_first_token_ms": None,
                },
            }
            self._prune_ended_calls()
            return
        call = self._calls.get(call_id)
        if call is None:
            return
        if event_type == "status":
            call["status"] = str(data.get("status", call["status"]))
        elif event_type == "transcript":
            entry = data.get("entry")
            if isinstance(entry, dict):
                call["transcript"].append(entry)
                del call["transcript"][:-MAX_TRANSCRIPT_ENTRIES]
                if entry.get("role") == "user":
                    call["turn_count"] = int(call.get("turn_count", 0)) + 1
        elif event_type == "tool_call":
            record = data.get("tool_call")
            if isinstance(record, dict):
                call["tool_calls"].append(record)
                del call["tool_calls"][:-MAX_TOOL_ENTRIES]
        elif event_type == "latency":
            latency = call["latency"]
            first_ms = data.get("first_token_ms")
            total_ms = data.get("total_ms")
            if isinstance(first_ms, int):
                latency["first_token_ms"] = first_ms
                current_max = latency.get("max_first_token_ms")
                latency["max_first_token_ms"] = first_ms if current_max is None else max(current_max, first_ms)
            if isinstance(total_ms, int):
                latency["last_turn_ms"] = total_ms
        elif event_type == "call_ended":
            call["active"] = False
            call["status"] = "ended"
            call["ended_at"] = data.get("ended_at", utc_now())
            call["duration_seconds"] = data.get("duration_seconds")

    def _prune_ended_calls(self) -> None:
        ended = sorted(
            (call for call in self._calls.values() if not call.get("active", False)),
            key=lambda call: str(call.get("ended_at") or ""),
        )
        removed = ended[: -MAX_RECENT_ENDED_CALLS] if len(ended) > MAX_RECENT_ENDED_CALLS else []
        for call in removed:
            self._calls.pop(str(call["call_id"]), None)
