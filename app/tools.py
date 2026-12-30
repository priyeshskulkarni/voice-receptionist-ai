"""LLM tool schemas and execution: calendar slots, booking, grounded FAQ."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .config import Settings
from .db import BookingValidationError, Database, SlotUnavailableError
from .faq import FAQKnowledgeBase

LOGGER = logging.getLogger(__name__)

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "check_availability",
            "description": (
                "Read open appointment slots for one date from the local SQLite calendar. "
                "Always call this before offering a time to the caller."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {
                        "type": "string",
                        "description": "Calendar date in YYYY-MM-DD format.",
                    }
                },
                "required": ["date"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "book_appointment",
            "description": (
                "Book one open slot after the caller confirmed their name, email, chosen slot "
                "and a short summary of what they need."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Caller full name."},
                    "email": {"type": "string", "description": "Caller email address."},
                    "slot": {
                        "type": "string",
                        "description": "Exact slot value returned by check_availability, for example 2026-12-29 09:00.",
                    },
                    "summary": {
                        "type": "string",
                        "description": "Short summary of the caller's project or request.",
                    },
                },
                "required": ["name", "email", "slot", "summary"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_faq",
            "description": (
                "Search the local FAQ knowledge base for pricing, services, hours and policies. "
                "Quote only the returned answer. Never invent prices."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Caller question or key words.",
                    }
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
]


class CheckAvailabilityArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: str = Field(min_length=8, max_length=10, pattern=r"^\d{4}-\d{2}-\d{2}$")


class BookAppointmentArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    email: str = Field(
        min_length=3,
        max_length=254,
        pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
    )
    slot: str = Field(min_length=10, max_length=16, pattern=r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
    summary: str = Field(min_length=1, max_length=500)


class LookupFaqArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=300)


class ToolRunner:
    """Executes the receptionist tools against SQLite, the FAQ file and an optional webhook."""

    def __init__(
        self,
        *,
        settings: Settings,
        db: Database,
        faq: FAQKnowledgeBase,
        http_client: httpx.AsyncClient | None = None,
    ):
        self.settings = settings
        self.db = db
        self.faq = faq
        self._http = http_client

    def _now(self) -> datetime:
        return datetime.now(ZoneInfo(self.settings.business_timezone))

    async def execute(self, name: str, raw_arguments: str) -> dict[str, Any]:
        """Run one tool call and always return a JSON-safe dict (never raises)."""
        try:
            arguments = json.loads(raw_arguments or "{}")
        except (ValueError, TypeError):
            return {"ok": False, "error": "Tool arguments were not valid JSON."}
        if not isinstance(arguments, dict):
            return {"ok": False, "error": "Tool arguments must be a JSON object."}
        handlers = {
            "check_availability": self._check_availability,
            "book_appointment": self._book_appointment,
            "lookup_faq": self._lookup_faq,
        }
        handler = handlers.get(name)
        if handler is None:
            return {"ok": False, "error": "Unknown tool: " + name}
        try:
            return await handler(arguments)
        except ValidationError:
            return {"ok": False, "error": "Invalid arguments for " + name + "."}
        except (BookingValidationError, SlotUnavailableError) as exc:
            return {"ok": False, "error": str(exc)}
        except ValueError:
            return {"ok": False, "error": "Invalid date. Use YYYY-MM-DD format."}
        except Exception:
            LOGGER.exception("Tool %s failed unexpectedly", name)
            return {"ok": False, "error": "The tool is temporarily unavailable."}

    async def _check_availability(self, arguments: dict[str, Any]) -> dict[str, Any]:
        args = CheckAvailabilityArgs.model_validate(arguments)
        slots = self.db.list_open_slots(args.date, now=self._now())
        if not slots:
            return {
                "ok": True,
                "date": args.date,
                "slots": [],
                "message": "No open slots on that date. Offer another weekday.",
            }
        return {"ok": True, "date": args.date, "slots": slots}

    async def _book_appointment(self, arguments: dict[str, Any]) -> dict[str, Any]:
        args = BookAppointmentArgs.model_validate(arguments)
        appointment = self.db.book(
            name=args.name,
            email=args.email,
            slot=args.slot,
            summary=args.summary,
            now=self._now(),
        )
        result: dict[str, Any] = {
            "ok": True,
            "appointment": appointment.to_dict(),
            "message": "Appointment confirmed and saved.",
            "webhook": await self._notify_webhook(appointment.to_dict()),
        }
        return result

    async def _lookup_faq(self, arguments: dict[str, Any]) -> dict[str, Any]:
        args = LookupFaqArgs.model_validate(arguments)
        result = self.faq.search(args.query)
        return {"ok": True, **result}

    async def _notify_webhook(self, appointment: dict[str, Any]) -> str:
        url = self.settings.booking_webhook_url.strip()
        if not url:
            return "disabled"
        payload = {"event": "appointment_booked", "appointment": appointment}
        client = self._http
        owns_client = client is None
        if client is None:
            client = httpx.AsyncClient(timeout=self.settings.webhook_timeout_seconds)
        try:
            for attempt in range(2):
                try:
                    response = await client.post(
                        url, json=payload, timeout=self.settings.webhook_timeout_seconds
                    )
                    if response.status_code < 300:
                        return "delivered"
                    LOGGER.warning(
                        "Booking webhook returned HTTP %s (attempt %s)", response.status_code, attempt + 1
                    )
                except httpx.HTTPError as exc:
                    LOGGER.warning(
                        "Booking webhook failed (attempt %s): %s", attempt + 1, type(exc).__name__
                    )
            return "failed"
        finally:
            if owns_client:
                await client.aclose()
