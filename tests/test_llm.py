"""Tests for the OpenAI streaming wrapper: timeouts, retries, tokens, barge-in."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from openai import APIConnectionError, APITimeoutError, BadRequestError, InternalServerError

from app.config import Settings
from app.llm import BargeInError, LLMUnavailableError, OpenAILLM
from app.tools import TOOL_SCHEMAS
from tests.helpers import ScriptedLLM, StubClient, make_settings, stream_chunk

REQUEST = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
MESSAGES = [{"role": "system", "content": "static test system line"}]


async def stream_of(chunks):
    for chunk in chunks:
        yield chunk


def api_error(kind: type, status: int):
    response = httpx.Response(status, request=REQUEST)
    return kind("provider error", response=response, body=None)


class OpenAILLMTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.settings = make_settings(
            ".",
            llm_api_key="test-value-not-real",
            llm_timeout_seconds=4.5,
            llm_max_tokens=123,
            llm_max_retries=2,
            llm_model="demo-model",
        )
        self.llm = OpenAILLM(self.settings)

    async def test_missing_api_key_raises_unavailable(self) -> None:
        settings = make_settings(".", llm_api_key="")
        llm = OpenAILLM(settings)
        with self.assertRaises(LLMUnavailableError):
            await llm.stream_turn(MESSAGES, TOOL_SCHEMAS, AsyncMock(), asyncio.Event())

    async def test_streams_content_and_passes_explicit_limits(self) -> None:
        self.llm._client = StubClient([stream_of([stream_chunk("Hello"), stream_chunk(" there")])])
        pieces: list[str] = []

        async def on_text(piece: str) -> None:
            pieces.append(piece)

        result = await self.llm.stream_turn(MESSAGES, TOOL_SCHEMAS, on_text, asyncio.Event())
        self.assertEqual(pieces, ["Hello", " there"])
        self.assertEqual(result.content, "Hello there")
        self.assertEqual(result.tool_calls, [])
        self.assertEqual(len(self.llm._client.completions.calls), 1)
        call = self.llm._client.completions.calls[0]
        self.assertEqual(call["model"], "demo-model")
        self.assertEqual(call["max_tokens"], 123)
        self.assertEqual(call["timeout"], 4.5)
        self.assertTrue(call["stream"])
        self.assertEqual(call["tool_choice"], "auto")
        self.assertEqual(call["tools"], TOOL_SCHEMAS)
        self.assertEqual(call["messages"], MESSAGES)

    async def test_tool_call_deltas_are_accumulated(self) -> None:
        chunks = [
            stream_chunk(tool_deltas=[{"index": 0, "id": "call_1", "name": "lookup_faq", "arguments": '{"que'}]),
            stream_chunk(tool_deltas=[{"index": 0, "arguments": 'ry": "pricing"}'}]),
        ]
        self.llm._client = StubClient([stream_of(chunks)])
        result = await self.llm.stream_turn(MESSAGES, TOOL_SCHEMAS, AsyncMock(), asyncio.Event())
        self.assertEqual(len(result.tool_calls), 1)
        tool_call = result.tool_calls[0]
        self.assertEqual(tool_call.id, "call_1")
        self.assertEqual(tool_call.name, "lookup_faq")
        self.assertEqual(tool_call.arguments, '{"query": "pricing"}')
        self.assertEqual(
            tool_call.to_message_dict(),
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "lookup_faq", "arguments": '{"query": "pricing"}'},
            },
        )

    async def test_barge_in_before_call(self) -> None:
        self.llm._client = StubClient([])
        cancel = asyncio.Event()
        cancel.set()
        with self.assertRaises(BargeInError):
            await self.llm.stream_turn(MESSAGES, TOOL_SCHEMAS, AsyncMock(), cancel)
        self.assertEqual(self.llm._client.completions.calls, [])

    async def test_barge_in_mid_stream_stops_tokens(self) -> None:
        self.llm._client = StubClient(
            [stream_of([stream_chunk("Hello"), stream_chunk(" again"), stream_chunk(" friend")])]
        )
        cancel = asyncio.Event()
        pieces: list[str] = []

        async def on_text(piece: str) -> None:
            pieces.append(piece)
            cancel.set()

        with self.assertRaises(BargeInError):
            await self.llm.stream_turn(MESSAGES, TOOL_SCHEMAS, on_text, cancel)
        self.assertEqual(pieces, ["Hello"])

    async def test_timeout_is_retried_then_succeeds(self) -> None:
        self.llm._client = StubClient(
            [APITimeoutError(REQUEST), stream_of([stream_chunk("Recovered")])]
        )
        sleep_mock = AsyncMock()
        with patch("app.llm.asyncio.sleep", new=sleep_mock):
            result = await self.llm.stream_turn(MESSAGES, TOOL_SCHEMAS, AsyncMock(), asyncio.Event())
        self.assertEqual(result.content, "Recovered")
        self.assertEqual(len(self.llm._client.completions.calls), 2)
        sleep_mock.assert_awaited_once()

    async def test_client_error_is_not_retried(self) -> None:
        self.llm._client = StubClient([api_error(BadRequestError, 400)])
        with patch("app.llm.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(LLMUnavailableError):
                await self.llm.stream_turn(MESSAGES, TOOL_SCHEMAS, AsyncMock(), asyncio.Event())
        self.assertEqual(len(self.llm._client.completions.calls), 1)

    async def test_server_error_is_retried_until_exhausted(self) -> None:
        self.llm._client = StubClient(
            [api_error(InternalServerError, 500), api_error(InternalServerError, 500), api_error(InternalServerError, 500)]
        )
        sleep_mock = AsyncMock()
        with patch("app.llm.asyncio.sleep", new=sleep_mock):
            with self.assertRaises(LLMUnavailableError):
                await self.llm.stream_turn(MESSAGES, TOOL_SCHEMAS, AsyncMock(), asyncio.Event())
        self.assertEqual(len(self.llm._client.completions.calls), 3)
        self.assertEqual(sleep_mock.await_count, 2)

    async def test_no_retry_after_tokens_were_spoken(self) -> None:
        async def broken_stream():
            yield stream_chunk("Hello")
            raise APIConnectionError(request=REQUEST)

        self.llm._client = StubClient([broken_stream()])
        pieces: list[str] = []

        async def on_text(piece: str) -> None:
            pieces.append(piece)

        with patch("app.llm.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(LLMUnavailableError):
                await self.llm.stream_turn(MESSAGES, TOOL_SCHEMAS, on_text, asyncio.Event())
        self.assertEqual(pieces, ["Hello"])
        self.assertEqual(len(self.llm._client.completions.calls), 1)

    async def test_cancel_during_retry_backoff_raises_barge_in(self) -> None:
        self.llm._client = StubClient([APITimeoutError(REQUEST)])
        cancel = asyncio.Event()

        async def fake_sleep(_seconds: float) -> None:
            cancel.set()

        with patch("app.llm.asyncio.sleep", new=AsyncMock(side_effect=fake_sleep)):
            with self.assertRaises(BargeInError):
                await self.llm.stream_turn(MESSAGES, TOOL_SCHEMAS, AsyncMock(), cancel)

    async def test_unexpected_stream_error_is_wrapped(self) -> None:
        async def weird_stream():
            yield stream_chunk("Hi")
            raise RuntimeError("weird")

        self.llm._client = StubClient([weird_stream()])
        with self.assertRaises(LLMUnavailableError):
            await self.llm.stream_turn(MESSAGES, TOOL_SCHEMAS, AsyncMock(), asyncio.Event())

    async def test_aclose_closes_client(self) -> None:
        stub = StubClient([])
        self.llm._client = stub
        await self.llm.aclose()
        self.assertTrue(stub.closed)
        self.assertIsNone(self.llm._client)


class ScriptedLLMHelperTests(unittest.IsolatedAsyncioTestCase):
    async def test_scripted_llm_replays_turns_and_raises(self) -> None:
        from app.llm import LLMUnavailableError as Error

        llm = ScriptedLLM(
            [
                {"chunks": ["Hi ", "there"]},
                {"chunks": [], "raises": Error("boom")},
            ]
        )
        pieces: list[str] = []

        async def on_text(piece: str) -> None:
            pieces.append(piece)

        first = await llm.stream_turn([], TOOL_SCHEMAS, on_text, asyncio.Event())
        self.assertEqual(first.content, "Hi there")
        self.assertEqual("".join(pieces), "Hi there")
        with self.assertRaises(Error):
            await llm.stream_turn([], TOOL_SCHEMAS, on_text, asyncio.Event())
        await llm.aclose()
        self.assertTrue(llm.closed)
        self.assertEqual(Settings().business_timezone, "America/New_York")


if __name__ == "__main__":
    unittest.main()
