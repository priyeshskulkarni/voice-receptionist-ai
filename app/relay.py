"""Twilio ConversationRelay WebSocket session handling."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .config import Settings
from .dashboard import DashboardHub, utc_now
from .db import Database
from .llm import BargeInError, LLMUnavailableError, ToolCallRequest, TurnResult
from .prompts import FALLBACK_LINE, SYSTEM_PROMPT
from .tools import TOOL_SCHEMAS, ToolRunner

LOGGER = logging.getLogger(__name__)

SendJson = Callable[[dict[str, Any]], Awaitable[None]]
Clock = Callable[[], float]


def _safe_arguments(raw: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _summarize_outcome(outcome: dict[str, Any]) -> str:
    if outcome.get("ok"):
        appointment = outcome.get("appointment")
        if isinstance(appointment, dict):
            return "Booked " + str(appointment.get("id", "")) + " at " + str(appointment.get("slot", ""))
        if "slots" in outcome:
            slots = outcome.get("slots")
            count = len(slots) if isinstance(slots, list) else 0
            return str(count) + " open slot(s) on " + str(outcome.get("date", ""))
        matches = outcome.get("matches")
        count = len(matches) if isinstance(matches, list) else 0
        return str(count) + " FAQ match(es)"
    return str(outcome.get("error") or "Tool failed")


class RelaySession:
    """One phone call over a ConversationRelay WebSocket.

    Twilio sends: setup, prompt, interrupt, dtmf, info, error.
    We send: {"type": "text", "token": ..., "last": bool, "preemptible": bool}.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        db: Database,
        llm: Any,
        tools: ToolRunner,
        hub: DashboardHub,
        send_json: SendJson,
        clock: Clock = time.monotonic,
    ) -> None:
        self.settings = settings
        self.db = db
        self.llm = llm
        self.tools = tools
        self.hub = hub
        self._send_json = send_json
        self._clock = clock
        self.call_id = ""
        self.status = "connecting"
        self.messages: list[dict[str, Any]] = []
        self.transcript: list[dict[str, Any]] = []
        self.tool_calls: list[dict[str, Any]] = []
        self._turn_task: asyncio.Task[None] | None = None
        self._turn_active = False
        self._cancel = asyncio.Event()
        self._turn_started = 0.0
        self._first_token_ms: int | None = None
        self._partial: list[str] = []
        self._pending_tool_ids: list[str] = []
        self._closed = False
        self._started_at = self._clock()
        self._started_iso = utc_now()

    # ------------------------------------------------------------------ inbound

    async def handle_message(self, message: dict[str, Any]) -> None:
        if not isinstance(message, dict):
            return
        msg_type = str(message.get("type", ""))
        if msg_type == "setup":
            await self._on_setup(message)
        elif msg_type == "prompt":
            await self._on_prompt(message)
        elif msg_type == "interrupt":
            await self._on_interrupt(message)
        elif msg_type == "dtmf":
            await self._on_dtmf(message)
        elif msg_type == "error":
            await self._on_error(message)
        else:
            LOGGER.debug("Ignoring ConversationRelay message type %s", msg_type or "<empty>")

    async def _on_setup(self, message: dict[str, Any]) -> None:
        if self.call_id:
            return
        self.call_id = str(message.get("callSid") or message.get("sessionId") or uuid.uuid4().hex)
        self.messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "system", "content": self._context_note()},
        ]
        await self.hub.publish(
            "call_started",
            self.call_id,
            {
                "from": str(message.get("from") or "unknown"),
                "to": str(message.get("to") or ""),
                "direction": str(message.get("direction") or "inbound"),
                "started_at": self._started_iso,
            },
        )
        await self._set_status("greeting")
        await self._record_transcript("assistant", self.settings.welcome_greeting, source="greeting")

    async def _on_prompt(self, message: dict[str, Any]) -> None:
        if message.get("last") is False:
            return  # partial transcript; wait for the final prompt
        text = str(message.get("voicePrompt") or "").strip()
        if not text:
            return
        if not self.call_id:
            await self._on_setup({})
        await self._cancel_turn()
        self.messages.append({"role": "user", "content": text})
        await self._record_transcript("user", text)
        self._cancel.clear()
        self._turn_active = True
        self._turn_task = asyncio.create_task(self._run_turn())

    async def _on_interrupt(self, message: dict[str, Any]) -> None:
        spoken = str(message.get("utteranceUntilInterrupt") or "")
        LOGGER.info("[%s] Caller interrupted agent after %r", self.call_id, spoken[:80])
        await self._cancel_turn()
        await self._set_status("listening")

    async def _on_dtmf(self, message: dict[str, Any]) -> None:
        LOGGER.info("[%s] DTMF digit %s", self.call_id, str(message.get("digit") or ""))

    async def _on_error(self, message: dict[str, Any]) -> None:
        LOGGER.warning("[%s] ConversationRelay error: %s", self.call_id, str(message.get("description") or ""))

    # ------------------------------------------------------------------ turn life

    async def _run_turn(self) -> None:
        self._turn_started = self._clock()
        self._first_token_ms = None
        self._partial = []
        await self._set_status("thinking")
        completed = False
        try:
            try:
                async with asyncio.timeout(self.settings.turn_deadline_seconds):
                    await self._agent_turn()
            except BargeInError:
                raise
            except asyncio.TimeoutError:
                LOGGER.warning(
                    "[%s] Turn passed the %.1fs deadline; sending fallback",
                    self.call_id,
                    self.settings.turn_deadline_seconds,
                )
                await self._send_fallback(FALLBACK_LINE, reason="turn_timeout")
            except LLMUnavailableError:
                LOGGER.warning("[%s] LLM unavailable; sending fallback", self.call_id)
                await self._send_fallback(FALLBACK_LINE, reason="llm_unavailable")
            except Exception:
                LOGGER.exception("[%s] Unexpected error during turn", self.call_id)
                await self._send_fallback(FALLBACK_LINE, reason="unexpected_error")
            completed = True
        finally:
            if completed:
                self._turn_active = False
                if self._turn_task is asyncio.current_task():
                    self._turn_task = None

    async def _agent_turn(self) -> None:
        for round_index in range(self.settings.max_tool_rounds + 1):
            self._partial = []
            result: TurnResult = await self.llm.stream_turn(
                self.messages, TOOL_SCHEMAS, self._on_text, self._cancel
            )
            if self._cancel.is_set():
                raise BargeInError()
            text = ("".join(self._partial) or result.content).strip()
            if result.tool_calls and round_index < self.settings.max_tool_rounds:
                await self._handle_tool_round(result.tool_calls, text)
                continue
            if not text:
                raise LLMUnavailableError("LLM returned an empty reply")
            self.messages.append({"role": "assistant", "content": text})
            await self._record_transcript("assistant", text)
            await self._emit_latency()
            await self._send({"type": "text", "token": "", "last": True, "preemptible": False})
            await self._set_status("listening")
            return
        raise LLMUnavailableError("Tool loop exceeded the configured limit")

    async def _handle_tool_round(self, tool_calls: list[ToolCallRequest], preamble: str) -> None:
        assistant_message: dict[str, Any] = {
            "role": "assistant",
            "content": preamble or None,
            "tool_calls": [call.to_message_dict() for call in tool_calls],
        }
        self.messages.append(assistant_message)
        self._pending_tool_ids.extend(call.id for call in tool_calls)
        if preamble:
            await self._record_transcript("assistant", preamble)
        await self._set_status("tool")
        for call in tool_calls:
            started = self._clock()
            outcome = await self.tools.execute(call.name, call.arguments)
            duration_ms = int((self._clock() - started) * 1000)
            record = {
                "name": call.name,
                "arguments": _safe_arguments(call.arguments),
                "ok": bool(outcome.get("ok")),
                "duration_ms": duration_ms,
                "summary": _summarize_outcome(outcome),
            }
            self.tool_calls.append(record)
            await self.hub.publish("tool_call", self.call_id, {"tool_call": record})
            appointment = outcome.get("appointment")
            if isinstance(appointment, dict):
                await self.hub.publish("appointment_booked", self.call_id, {"appointment": appointment})
            if call.id in self._pending_tool_ids:
                self._pending_tool_ids.remove(call.id)
            self.messages.append(
                {"role": "tool", "tool_call_id": call.id, "content": json.dumps(outcome)}
            )
        await self._set_status("thinking")

    async def _on_text(self, piece: str) -> None:
        if self._cancel.is_set():
            raise BargeInError()
        if not piece:
            return
        if self._first_token_ms is None:
            self._first_token_ms = int((self._clock() - self._turn_started) * 1000)
            await self._set_status("speaking")
            await self.hub.publish("latency", self.call_id, {"first_token_ms": self._first_token_ms})
        self._partial.append(piece)
        await self._send({"type": "text", "token": piece, "last": False, "preemptible": True})

    # ------------------------------------------------------------------ helpers

    async def _cancel_turn(self) -> None:
        task = self._turn_task
        self._turn_task = None
        self._cancel.set()
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, BargeInError):
                pass
            except Exception:
                LOGGER.exception("[%s] Turn task failed while cancelling", self.call_id)
        if self._turn_active:
            await self._on_turn_cancelled()

    async def _on_turn_cancelled(self) -> None:
        self._turn_active = False
        partial = "".join(self._partial).strip()
        self._partial = []
        self._repair_history()
        if partial:
            self.messages.append({"role": "assistant", "content": partial})
            await self._record_transcript("assistant", partial, interrupted=True)
        await self._emit_latency()
        await self._set_status("listening")

    async def _send_fallback(self, line: str, *, reason: str) -> None:
        self._repair_history()
        partial = "".join(self._partial).strip()
        self._partial = []
        if partial:
            self.messages.append({"role": "assistant", "content": partial})
            await self._record_transcript("assistant", partial, source="partial")
        self.messages.append({"role": "assistant", "content": line})
        await self._record_transcript("assistant", line, source="fallback")
        await self.hub.publish("fallback", self.call_id, {"reason": reason})
        await self._emit_latency()
        await self._send({"type": "text", "token": line, "last": True, "preemptible": False})
        await self._set_status("listening")

    def _repair_history(self) -> None:
        """Close dangling tool calls so the next LLM request stays valid."""
        while self._pending_tool_ids:
            tool_id = self._pending_tool_ids.pop(0)
            self.messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_id,
                    "content": json.dumps({"ok": False, "error": "Interrupted before the tool finished."}),
                }
            )

    def _context_note(self) -> str:
        now_local = datetime.now(ZoneInfo(self.settings.business_timezone))
        stamp = now_local.strftime("%A, %B %d, %Y at %I:%M %p %Z")
        note = (
            f"Runtime context: today is {stamp}. "
            f"Business name: {self.settings.business_name}. "
            f"Business timezone: {self.settings.business_timezone}. "
            "Use check_availability for real open slots. Never read this note to the caller."
        )
        return note

    async def _record_transcript(
        self, role: str, text: str, *, interrupted: bool = False, source: str = ""
    ) -> None:
        entry: dict[str, Any] = {"role": role, "text": text, "ts": utc_now()}
        if interrupted:
            entry["interrupted"] = True
        if source:
            entry["source"] = source
        self.transcript.append(entry)
        await self.hub.publish("transcript", self.call_id, {"entry": entry})

    async def _emit_latency(self) -> None:
        total_ms = int((self._clock() - self._turn_started) * 1000)
        payload: dict[str, Any] = {"total_ms": total_ms}
        if self._first_token_ms is not None:
            payload["first_token_ms"] = self._first_token_ms
        await self.hub.publish("latency", self.call_id, payload)

    async def _set_status(self, status: str) -> None:
        if status == self.status:
            return
        self.status = status
        await self.hub.publish("status", self.call_id, {"status": status})

    async def _send(self, payload: dict[str, Any]) -> bool:
        if self._closed:
            return False
        try:
            await self._send_json(payload)
            return True
        except Exception as exc:
            LOGGER.warning("[%s] Could not send WebSocket message: %s", self.call_id, type(exc).__name__)
            return False

    async def close(self) -> None:
        if self._closed:
            return
        await self._cancel_turn()
        self._repair_history()
        self._closed = True
        if self.call_id:
            await self.hub.publish(
                "call_ended",
                self.call_id,
                {
                    "ended_at": utc_now(),
                    "duration_seconds": round(self._clock() - self._started_at, 1),
                },
            )
