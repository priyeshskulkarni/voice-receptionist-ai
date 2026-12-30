"""Streaming LLM client with explicit timeout, retry, token cap and barge-in."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI

from .config import Settings

LOGGER = logging.getLogger(__name__)

RETRYABLE_STATUS = {408, 409, 429}


class LLMUnavailableError(RuntimeError):
    """The model could not produce a reply. The caller sends fallback speech."""


class BargeInError(Exception):
    """The caller interrupted the agent while it was streaming."""


@dataclass
class ToolCallRequest:
    id: str
    name: str
    arguments: str

    def to_message_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.arguments},
        }


@dataclass
class TurnResult:
    content: str = ""
    tool_calls: list[ToolCallRequest] = field(default_factory=list)


TokenCallback = Callable[[str], Awaitable[None]]


def _is_retryable(exc: Exception) -> bool:
    if isinstance(exc, APIStatusError):
        return exc.status_code in RETRYABLE_STATUS or exc.status_code >= 500
    return isinstance(exc, (APITimeoutError, APIConnectionError, asyncio.TimeoutError, OSError))


class OpenAILLM:
    """Thin async wrapper around an OpenAI-compatible chat completions API."""

    def __init__(self, settings: Settings):
        self._settings = settings
        self._client: AsyncOpenAI | None = None

    def _get_client(self) -> AsyncOpenAI:
        if not self._settings.llm_api_key:
            raise LLMUnavailableError("LLM_API_KEY is not configured")
        if self._client is None:
            self._client = AsyncOpenAI(
                api_key=self._settings.llm_api_key,
                base_url=self._settings.llm_base_url or None,
                max_retries=0,
                timeout=self._settings.llm_timeout_seconds,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None

    async def stream_turn(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_text: TokenCallback,
        cancel_event: asyncio.Event,
    ) -> TurnResult:
        """Stream one assistant turn. Retries only before any token was spoken."""
        if cancel_event.is_set():
            raise BargeInError()
        client = self._get_client()
        attempts = max(0, int(self._settings.llm_max_retries)) + 1
        state = {"emitted": False}

        async def guarded_text(piece: str) -> None:
            state["emitted"] = True
            await on_text(piece)

        for attempt in range(attempts):
            try:
                stream = await client.chat.completions.create(
                    model=self._settings.llm_model,
                    messages=messages,
                    tools=tools,
                    tool_choice="auto",
                    stream=True,
                    max_tokens=self._settings.llm_max_tokens,
                    timeout=self._settings.llm_timeout_seconds,
                )
                return await self._consume_stream(stream, guarded_text, cancel_event, state)
            except (BargeInError, LLMUnavailableError):
                raise
            except (APITimeoutError, APIConnectionError, APIStatusError, asyncio.TimeoutError, OSError) as exc:
                final_attempt = attempt == attempts - 1
                if state["emitted"] or not _is_retryable(exc) or final_attempt:
                    raise LLMUnavailableError(f"LLM request failed: {type(exc).__name__}") from exc
                backoff = min(2.0, 0.4 * (2 ** attempt))
                LOGGER.warning(
                    "LLM call failed (%s). Retry %s/%s in %.1fs",
                    type(exc).__name__,
                    attempt + 1,
                    attempts - 1,
                    backoff,
                )
                await asyncio.sleep(backoff)
                if cancel_event.is_set():
                    raise BargeInError() from exc
        raise LLMUnavailableError("LLM request failed after all retries")

    async def _consume_stream(
        self,
        stream: Any,
        on_text: TokenCallback,
        cancel_event: asyncio.Event,
        state: dict[str, bool],
    ) -> TurnResult:
        content_parts: list[str] = []
        pending_calls: dict[int, dict[str, str]] = {}
        try:
            async for chunk in stream:
                if cancel_event.is_set():
                    raise BargeInError()
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                if delta is None:
                    continue
                piece = getattr(delta, "content", None)
                if piece:
                    content_parts.append(piece)
                    state["emitted"] = True
                    await on_text(piece)
                for call in getattr(delta, "tool_calls", None) or []:
                    index = int(getattr(call, "index", 0) or 0)
                    entry = pending_calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
                    call_id = getattr(call, "id", None)
                    if call_id:
                        entry["id"] = str(call_id)
                    function = getattr(call, "function", None)
                    if function is not None:
                        name = getattr(function, "name", None)
                        arguments = getattr(function, "arguments", None)
                        if name:
                            entry["name"] += str(name)
                        if arguments:
                            entry["arguments"] += str(arguments)
        except (BargeInError, LLMUnavailableError):
            raise
        except (APITimeoutError, APIConnectionError, APIStatusError, asyncio.TimeoutError, OSError):
            raise
        except Exception as exc:
            raise LLMUnavailableError(f"LLM stream interrupted: {type(exc).__name__}") from exc

        if cancel_event.is_set():
            raise BargeInError()
        tool_calls = [
            ToolCallRequest(
                id=entry["id"] or f"call_{index}",
                name=entry["name"],
                arguments=entry["arguments"] or "{}",
            )
            for index, entry in sorted(pending_calls.items())
            if entry["name"]
        ]
        return TurnResult(content="".join(content_parts), tool_calls=tool_calls)
