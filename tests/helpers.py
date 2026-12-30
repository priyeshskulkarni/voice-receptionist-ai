"""Shared offline test helpers: settings, fake LLM, fake OpenAI stream chunks."""

from __future__ import annotations

import asyncio
import copy
import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

from app.config import Settings
from app.llm import BargeInError, ToolCallRequest, TurnResult

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REAL_FAQ_PATH = PROJECT_ROOT / "data" / "faq.json"


def make_settings(tmpdir: str | Path, **overrides: Any) -> Settings:
    """Settings for tests: temp SQLite DB, offline-safe defaults, no real keys."""
    base = Settings(
        database_path=str(Path(tmpdir) / "agent.db"),
        faq_path=str(REAL_FAQ_PATH),
        validate_twilio_signature=False,
        llm_api_key="",
        llm_timeout_seconds=3.0,
        llm_max_retries=0,
        turn_deadline_seconds=5.0,
    )
    return replace(base, **overrides)


def make_tool_call(call_id: str, name: str, arguments: dict[str, Any]) -> ToolCallRequest:
    return ToolCallRequest(id=call_id, name=name, arguments=json.dumps(arguments))


def first_open_slot(settings: Settings, db: Any) -> tuple[str, str]:
    """Return (date, slot) for the next weekday that has an open slot."""
    day = datetime.now(ZoneInfo(settings.business_timezone)).date() + timedelta(days=1)
    for _ in range(14):
        if day.weekday() < 5:
            slots = db.list_open_slots(day.isoformat())
            if slots:
                return day.isoformat(), slots[0]
        day += timedelta(days=1)
    raise AssertionError("No open slot found in the seeded calendar")


class ScriptedLLM:
    """Fake LLM. Each turn is a dict with optional keys:

    chunks: list[str] tokens to stream
    tool_calls: list[ToolCallRequest]
    raises: exception raised after streamed chunks
    hold_after: index of a chunk after which the turn waits on release
    started / release: asyncio.Event pair for gated turns
    """

    def __init__(self, turns: list[dict[str, Any]] | None = None):
        self.turns = list(turns or [])
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    async def stream_turn(self, messages, tools, on_text, cancel_event):
        self.calls.append({"messages": copy.deepcopy(messages), "tools": tools})
        if not self.turns:
            return TurnResult(content="")
        turn = self.turns.pop(0)
        chunks = turn.get("chunks", [])
        for index, piece in enumerate(chunks):
            if cancel_event.is_set():
                raise BargeInError()
            delay = float(turn.get("delay", 0.0) or 0.0)
            if delay > 0:
                await asyncio.sleep(delay)
            await on_text(piece)
            if turn.get("hold_after") == index:
                started = turn.get("started")
                if started is not None:
                    started.set()
                release = turn.get("release")
                if release is not None:
                    await release.wait()
        if cancel_event.is_set():
            raise BargeInError()
        raises = turn.get("raises")
        if raises is not None:
            raise raises
        return TurnResult(
            content="".join(chunks),
            tool_calls=list(turn.get("tool_calls", [])),
        )

    async def aclose(self) -> None:
        self.closed = True


def stream_chunk(content: str | None = None, tool_deltas: list[dict[str, Any]] | None = None) -> SimpleNamespace:
    """Build an object shaped like an OpenAI streaming chunk."""
    deltas = []
    for delta in tool_deltas or []:
        function = SimpleNamespace(
            name=delta.get("name"),
            arguments=delta.get("arguments"),
        )
        deltas.append(
            SimpleNamespace(
                index=delta.get("index", 0),
                id=delta.get("id"),
                function=function,
            )
        )
    delta_obj = SimpleNamespace(content=content, tool_calls=deltas or None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta_obj)])


class StubCompletions:
    def __init__(self, outcomes: list[Any]):
        self.outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class StubClient:
    """Shape-compatible stand-in for AsyncOpenAI used by OpenAILLM unit tests."""

    def __init__(self, outcomes: list[Any]):
        self.completions = StubCompletions(outcomes)
        self.chat = SimpleNamespace(completions=self.completions)
        self.closed = False

    async def close(self) -> None:
        self.closed = True
