"""FastAPI app: Twilio webhook, ConversationRelay WebSocket, dashboard and API."""

from __future__ import annotations

import asyncio
import html
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from twilio.request_validator import RequestValidator

from .config import Settings
from .dashboard import DashboardHub
from .db import Database
from .faq import FAQKnowledgeBase
from .llm import OpenAILLM
from .relay import RelaySession
from .tools import TOOL_SCHEMAS, ToolRunner

LOGGER = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
TWIML_CONTENT_TYPE = "application/xml"
DASHBOARD_HEARTBEAT_SECONDS = 15.0


def build_twiml(settings: Settings, ws_url: str) -> str:
    """Return TwiML that connects the call to our ConversationRelay WebSocket."""
    attributes: list[tuple[str, str]] = [
        ("url", ws_url),
        ("welcomeGreeting", settings.welcome_greeting),
        ("welcomeGreetingInterruptible", "speech"),
        ("language", settings.relay_language),
        ("interruptible", "any"),
        ("interruptSensitivity", "high"),
        ("speechTimeout", "auto"),
        ("echoPromptFiltering", "true"),
    ]
    if settings.relay_tts_provider:
        attributes.append(("ttsProvider", settings.relay_tts_provider))
    if settings.relay_voice:
        attributes.append(("voice", settings.relay_voice))
    rendered = " ".join(
        name + '="' + html.escape(value, quote=True) + '"' for name, value in attributes
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response><Connect><ConversationRelay " + rendered + " /></Connect></Response>"
    )


def resolve_ws_url(settings: Settings, request: Request) -> str:
    base = settings.public_base_url.strip().rstrip("/")
    if not base:
        base = str(request.base_url).rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://"):]
    return base + "/ws/relay"


def signature_url(settings: Settings, request: Request) -> str:
    base = settings.public_base_url.strip().rstrip("/")
    if not base:
        return str(request.url)
    query = request.url.query
    return base + request.url.path + ("?" + query if query else "")


def create_app(settings: Settings | None = None, llm: Any | None = None) -> FastAPI:
    """Build the FastAPI app. `llm` can be replaced for tests."""
    resolved = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        logging.basicConfig(
            level=getattr(logging, resolved.log_level.upper(), logging.INFO),
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
        database = Database(resolved.database_path)
        database.init()
        knowledge = FAQKnowledgeBase.load(resolved.faq_path)
        http_client = httpx.AsyncClient(timeout=resolved.webhook_timeout_seconds)
        tools = ToolRunner(
            settings=resolved, db=database, faq=knowledge, http_client=http_client
        )
        hub = DashboardHub(database)
        llm_client = llm if llm is not None else OpenAILLM(resolved)
        application.state.settings = resolved
        application.state.db = database
        application.state.hub = hub
        application.state.tools = tools
        application.state.llm = llm_client
        for issue in resolved.config_issues():
            LOGGER.warning("Configuration: %s", issue)
        if not resolved.validate_twilio_signature:
            LOGGER.warning("Twilio signature validation is OFF (local development only).")
        if llm is None and not resolved.llm_api_key:
            LOGGER.warning("LLM_API_KEY is empty. The agent will answer with safe fallback speech.")
        try:
            yield
        finally:
            await http_client.aclose()
            close = getattr(llm_client, "aclose", None)
            if close is not None:
                await close()

    application = FastAPI(
        title="Voice Receptionist",
        description="AI inbound receptionist and lead qualifier on Twilio ConversationRelay.",
        version="0.1.0",
        lifespan=lifespan,
    )

    @application.get("/")
    async def dashboard_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", media_type="text/html")

    @application.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "voice-receptionist"}

    @application.get("/api/state")
    async def api_state(request: Request) -> dict[str, Any]:
        hub: DashboardHub = request.app.state.hub
        return hub.snapshot()

    @application.post("/twilio/voice")
    async def twilio_voice(request: Request) -> Response:
        form = await request.form()
        params = {str(key): str(value) for key, value in form.items()}
        if resolved.validate_twilio_signature:
            if not resolved.twilio_auth_token:
                LOGGER.error("Rejecting webhook: signature validation is on but TWILIO_AUTH_TOKEN is empty")
                return JSONResponse(
                    {
                        "detail": (
                            "Twilio signature validation is enabled but TWILIO_AUTH_TOKEN is not set. "
                            "Set the token or turn off VALIDATE_TWILIO_SIGNATURE for local tests."
                        )
                    },
                    status_code=503,
                )
            provided = request.headers.get("X-Twilio-Signature", "")
            validator = RequestValidator(resolved.twilio_auth_token)
            if not provided or not validator.validate(signature_url(resolved, request), params, provided):
                LOGGER.warning("Rejected Twilio webhook with an invalid or missing signature")
                return JSONResponse({"detail": "Invalid Twilio signature."}, status_code=403)
        body = build_twiml(resolved, resolve_ws_url(resolved, request))
        return Response(content=body, media_type=TWIML_CONTENT_TYPE)

    @application.websocket("/ws/relay")
    async def relay_socket(websocket: WebSocket) -> None:
        await websocket.accept()
        state = websocket.app.state
        session = RelaySession(
            settings=state.settings,
            db=state.db,
            llm=state.llm,
            tools=state.tools,
            hub=state.hub,
            send_json=websocket.send_json,
        )
        try:
            while True:
                try:
                    message = await websocket.receive_json()
                except (ValueError, TypeError):
                    LOGGER.warning("Ignoring non-JSON frame from ConversationRelay")
                    continue
                if isinstance(message, dict):
                    await session.handle_message(message)
        except WebSocketDisconnect:
            pass
        finally:
            await session.close()

    @application.websocket("/ws/dashboard")
    async def dashboard_socket(websocket: WebSocket) -> None:
        await websocket.accept()
        hub: DashboardHub = websocket.app.state.hub
        queue = hub.subscribe()
        try:
            await websocket.send_json(hub.snapshot())
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=DASHBOARD_HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    event = {"type": "ping"}
                try:
                    await websocket.send_json(event)
                except Exception:
                    break
        except WebSocketDisconnect:
            pass
        finally:
            hub.unsubscribe(queue)

    return application


app = create_app()


if __name__ == "__main__":
    import uvicorn

    runtime = Settings.from_env()
    uvicorn.run("app.main:app", host=runtime.host, port=runtime.port)
